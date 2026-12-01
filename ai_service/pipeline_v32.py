# -*- coding: utf-8 -*-
"""
v3.2 双模型流水线 — 母稿生成（本地Ollama搭框架 + 云端API外扩）
============================================================
Stage 1: Ollama本地大模型 + 向量知识库 → 搭建母稿框架
Stage 2: DeepSeek云端API + 联网搜索 → 外扩补强
Stage 3: Ollama本地大模型 → 格式校验

Ollama未就绪时，Stage 1/3自动降级为云端API
"""
import sys
import os
import json
import time
import re
import requests
from datetime import datetime

# 路径设置
AI_SERVICE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)))
PIPELINE_VERSION = "pipeline_v32+summary-contract-v15/2026-10-27"
sys.path.insert(0, AI_SERVICE_DIR)
# 注意：这里曾经有一行 os.chdir(AI_SERVICE_DIR) —— 已删除。
# 模块顶层修改进程 cwd 是危险副作用：任何 import 本模块的调用方都会被改变工作目录，
# 只能靠调用方 try/finally 恢复。本模块内所有路径都用 AI_SERVICE_DIR 绝对路径或
# settings 解析，不依赖 cwd，因此无需 chdir。

from config.settings import settings
from services.chart_lint import (
    build_prompt_rules, check_placement, fix_dangling_chart_deixis, lint_text,
    normalize_article, repair_degenerate_range_charts,
)
from services.article_evidence import (
    literature_content_issue, local_article_content_issue, web_excerpt_applies_to,
)
from services.article_materials import filter_for_article, build_evidence_pack
from services.article_claims import build_claim_ledger, prompt_claim_constraints, check_core_claim_charts, normalize_core_claim_charts
from services.article_scope import ensure_shared_scope
from services.article_sentence_gate import apply_sentence_gate
from services.article_sentence_slots import prompt_rules as sentence_slot_rules
from services.article_paragraphs import paragraph_claim_report
from services.article_plan import build_plan_seed, parse_plan
from services.article_length import length_policy
from services.article_medical_review import review_medical_interpretation, interpretation_guardrails
from services.article_checkpoints import new_run as new_checkpoint_run, save as save_checkpoint, checkpointed, fingerprint
from utils.network import local_direct_proxies
from llm.budget_context import current_scope, estimate_prompt_tokens

# 完整摘要保留在evidence；提示词选文由article_materials按总预算生成并记录截断。

# 母稿的 15 个结构标签：校验与"标签笔误修复"共用同一份清单，
# 避免两处各写一份、改一处漏一处。
MOTHER_TAGS = [
    "【#META#】", "【#ALL_INTRO#】", "【#SUMMARY_FAST#】", "【#SUMMARY_DEEP#】",
    "【#SUMMARY_ALL#】", "【#COMMON_BEGIN#】", "【#COMMON_END#】",
    "【#DEEP_PLUS_BEGIN#】", "【#DEEP_PLUS_END#】",
    "【#DEBATE_ZONE_BEGIN#】", "【#DEBATE_ZONE_END#】",
    "【#CONCLUDE_FAST#】", "【#CONCLUDE_DEEP#】", "【#CONCLUDE_ALL#】",
    "【#REF_LIST#】",
]


def repair_tag_typos(article):
    """把母稿标签的书写笔误掰正（只改标记字符，不动正文）。

    实测样本：模型把 `【#CONCLUDE_ALL#】` 写成 `【CONCLUDE_ALL#】`——
    正文内容完整，只是分隔符少了一个 `#`。这种错误可以无歧义判定，
    但**不能扩成"缺标签就补"**：只有同时满足以下三条才修
      1. 标签名与 15 个母稿标签完全一致；
      2. 正文里该正确标签出现 0 次（不会造出第二个同名标签）；
      3. 笔误写法在正文里只出现 1 次（不是多处残缺、无法判断归属）。
    任一条不满足就原样保留，让 stage3 如实判失败。

    返回 (修复后文章, 修复记录)。修复记录进 validation，便于审计。
    """
    if not article:
        return article, []
    repaired = article
    repairs = []
    for tag in MOTHER_TAGS:
        if tag in repaired:
            continue
        name = tag.strip("【#】")
        pattern = re.compile(r"【\s*#?\s*" + re.escape(name) + r"\s*#?\s*】")
        matches = list(pattern.finditer(repaired))
        if len(matches) != 1:
            continue
        repaired = repaired[:matches[0].start()] + tag + repaired[matches[0].end():]
        repairs.append(f"{matches[0].group(0)} → {tag}")
    return repaired, repairs


# ======================== 配置 ========================
# 云端API
DEEPSEEK_API_KEY = settings.DEEPSEEK_API_KEY
DEEPSEEK_API_BASE = settings.DEEPSEEK_API_BASE or "https://api.deepseek.com/v1"
DEEPSEEK_MODEL = settings.DEEPSEEK_MODEL or "deepseek-chat"

# Ollama本地API
OLLAMA_API_BASE = os.getenv("OLLAMA_API_BASE", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5-7b-q4km")  # 本地导入的gguf模型（D盘存储）

# 本地模型上下文自适应策略：优先8192，资源不足自动降级（6G显存兜底2048）
# 说明：4096上下文对"素材+完整框架输出"不足（实测生成截断），故提到8192；
#      本机Ollama在超大上下文下可通过CPU卸载兜底运行，8192可稳定跑通。
NUM_CTX_TIERS = [8192, 6144, 4096, 2048]    # 从高到低的档位
OLLAMA_NUM_CTX = int(os.getenv("OLLAMA_NUM_CTX", "8192"))  # 目标上下文（可用环境变量覆盖）
# 推理后模型显存驻留时长（Ollama keep_alive，秒；"0"=立即卸载）。
# 为什么默认 "0"：Ollama 默认驻留 5 分钟会一直占着约 4G 显存，期间本进程
# Stage 0 的 bge-reranker（CrossEncoder 自动上 GPU）predict 触发原生
# SIGSEGV——except Exception 捕不住，直接带走整个服务进程（2026-10-23 实证，
# 详见 docs/11 §7.10）。卸载后下次调用重新加载（OS 页缓存内约数秒）。
OLLAMA_KEEP_ALIVE = os.getenv("OLLAMA_KEEP_ALIVE", "0")
# 卸载到 GPU 的层数上限；空=不限制。显存紧张时设小（如 "20"）让部分层走 CPU。
OLLAMA_NUM_GPU = os.getenv("OLLAMA_NUM_GPU", "").strip()
# 资源不足类错误（显存/OOM等）→ 降级到更小上下文可缓解
_RESOURCE_ERR_MSG = ("memory", "oom", "vram", "allocation", "no space", "capacity", "resource")
# 提示词超长类错误（prompt超过上下文长度）→ 降级只会更糟，直接失败
_PROMPT_TOO_LONG_MSG = ("exceeds maximum context", "context length", "prompt token count",
                        "too long", "sequence too long", "window too small")

# 输出目录（D盘，避免C盘空间不足）
OUTPUT_DIR = os.getenv("PIPELINE_OUTPUT_DIR", os.path.join(AI_SERVICE_DIR, "test_results", "v32_pipeline"))
os.makedirs(OUTPUT_DIR, exist_ok=True)


# ======================== Ollama可用性检测 ========================
def check_ollama():
    """检测Ollama是否可用"""
    try:
        resp = requests.get(f"{OLLAMA_API_BASE}/api/tags", timeout=5)
        if resp.status_code == 200:
            models = resp.json().get("models", [])
            model_names = [m.get("name", "") for m in models]
            print(f"  ✓ Ollama可用，已安装模型：{model_names}")
            if OLLAMA_MODEL not in str(model_names):
                print(f"  ⚠ 目标模型 {OLLAMA_MODEL} 未安装，可用的有：{model_names}")
                if model_names:
                    return True, model_names[0]  # 用第一个可用模型
            return True, OLLAMA_MODEL
        return False, None
    except Exception as e:
        print(f"  ✗ Ollama不可用：{e}")
        return False, None


# ======================== 本地大模型调用（Ollama） ========================
def _model_stub(label: str, tracker: dict):
    """隔离测试用的模型替身。返回固定母稿，**不调任何模型**。

    只由环境变量 `MODEL_STUB=1` 开启（`MODEL_STUB_FILE` 指向母稿文件）。
    普通运行不设这两个变量，这里直接返回 None，走原路径。

    `tracker` 里记 `provider=test_stub` 和 `model=stub`，这样下游的 trace /
    候选报告能看出"这条不是真模型产的"，不会被误当成真实生成记录。
    """
    if os.getenv("MODEL_STUB", "").strip() not in ("1", "true", "yes"):
        return None
    path = os.getenv("MODEL_STUB_FILE", "").strip()
    if not path or not os.path.exists(path):
        # 开了开关却没给文件：宁可报错，也不要静默返回空串让上层以为"模型输出为空"
        raise RuntimeError(f"MODEL_STUB=1 但 MODEL_STUB_FILE 不存在：{path!r}")
    with open(path, encoding="utf-8") as fh:
        text = fh.read()

    # 延迟开关：用来构造"上游太慢"的超时场景（隔离测试专用）
    _delay = os.getenv("MODEL_STUB_DELAY", "").strip()
    if _delay:
        try:
            _sec = float(_delay)
        except ValueError:
            _sec = 0.0
        if _sec > 0:
            print(f"  [stub] 人为延迟 {_sec}s（构造超时场景）")
            time.sleep(_sec)

    # 调用计数：验证"重试不重复生成"时靠它核对
    _counter = os.getenv("MODEL_STUB_COUNTER", "").strip()
    if _counter:
        try:
            with open(_counter, "a", encoding="utf-8") as cf:
                cf.write(f"{label}\n")
        except Exception:
            pass

    tracker["provider"] = "test_stub"
    tracker["model"] = "stub"
    tracker["stub_label"] = label
    tracker.setdefault("resolved_cloud_models", []).append("test_stub")
    print(f"  [stub] label={label} 返回固定母稿 {len(text)} 字符（未调用模型）")
    return text


class _HTTPStatusError(RuntimeError):
    """出站返回非 200：带状态码，供预算账本区分 4xx（退还）/ 5xx（未知）。"""

    def __init__(self, message, status_code):
        super().__init__(message)
        self.status_code = int(status_code)


def _begin_attempt(messages, *, model, source, max_output_tokens):
    """真实出站前预扣。

    只有 runner 绑定了任务作用域才记账；``current_scope()`` 为 None（聊天等
    无任务调用、直调测试）时返回 None，不碰账本，行为与改动前一致。
    预扣失败会抛 ``BudgetExhausted``，此时请求不会发出。
    """
    scope = current_scope()
    ledger = getattr(scope, "ledger", None) if scope else None
    if ledger is None:
        return None
    tokens = estimate_prompt_tokens(messages) + int(max_output_tokens or 0)
    return ledger.reserve_attempt(
        scope.task_id, run_id=scope.run_id, step_id=scope.step_id,
        tokens=tokens, model=model, source=source,
        chain_id=scope.chain_id, role_id=scope.step_id)


def _settle_attempt(reservation, usage, *, model, http_status=200,
                    input_key="prompt_tokens", output_key="completion_tokens"):
    """成功返回后按上游 usage 结算；缺 usage 记 unknown（保留预扣，不写 0）。"""
    ledger = getattr(reservation, "ledger", None) if reservation else None
    if ledger is None:
        return
    usage = usage or {}
    try:
        input_tokens = int(usage.get(input_key) or 0)
        output_tokens = int(usage.get(output_key) or 0)
    except (TypeError, ValueError):
        input_tokens = output_tokens = 0
    if input_tokens <= 0 and output_tokens <= 0:
        ledger.settle_unknown(reservation.ledger_id, reason="USAGE_MISSING",
                              http_status=http_status)
        return
    ledger.settle_attempt(reservation.ledger_id,
                          actual_tokens=input_tokens + output_tokens,
                          input_tokens=input_tokens, output_tokens=output_tokens,
                          model=model, http_status=http_status)


def _note_attempt_failure(reservation, exc):
    """失败尝试分类记账：超时 / 上游结果未知 / 上游明确拒绝（可退还）。"""
    ledger = getattr(reservation, "ledger", None) if reservation else None
    if ledger is None:
        return
    code = str(getattr(exc, "code", "") or exc.__class__.__name__).upper()
    if isinstance(exc, requests.Timeout):
        ledger.mark_attempt_timeout(reservation.ledger_id, error_code=code)
        return
    status = getattr(exc, "status_code", None)
    try:
        status = int(status) if status is not None else None
    except (TypeError, ValueError):
        status = None
    # 4xx（不含 408/409）是上游明确拒绝、未产生生成费用 → 退还且不计调用数
    if status is not None and 400 <= status < 500 and status not in (408, 409):
        ledger.cancel_reservation(reservation.ledger_id, reason=f"HTTP_{status}")
        return
    # 连接中断 / 5xx / 解析失败：无法确认上游是否已执行 → 保留预扣并标未知
    ledger.mark_attempt_unknown(reservation.ledger_id, error_code=code,
                                http_status=status)


def call_ollama(prompt, system, model_name, tracker, label, temp=0.3, max_tokens=1200):
    """
    调用Ollama本地大模型：
      - num_ctx 自适应降级：优先目标上下文（默认8192），显存/资源不足自动降档；
      - keep_alive（默认0=推理后立即卸载）：避免模型常驻显存与 bge-reranker
        抢 GPU 触发原生 SIGSEGV（见模块顶部 OLLAMA_KEEP_ALIVE 注释）；
      - OLLAMA_NUM_GPU 设了则限制卸载到 GPU 的层数。
    返回生成内容；全部档位失败返回None。
    """
    _stub = _model_stub(label, tracker)
    if _stub is not None:
        return _stub
    headers = {"Content-Type": "application/json"}
    # 构建档位列表：不超过目标值，从高到低
    tiers = [c for c in NUM_CTX_TIERS if c <= OLLAMA_NUM_CTX] or [NUM_CTX_TIERS[-1]]
    last_err = None
    for num_ctx in tiers:
        options = {"temperature": temp, "num_predict": max_tokens, "num_ctx": num_ctx}
        if OLLAMA_NUM_GPU:
            options["num_gpu"] = int(OLLAMA_NUM_GPU)
        payload = {
            "model": model_name,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": prompt}],
            "stream": False,
            "keep_alive": OLLAMA_KEEP_ALIVE,
            "options": options,
        }
        for attempt in range(2):
            # 每个档位 × 每次尝试都是一次真实出站；有任务作用域才预扣，
            # 无作用域（runner 之外）返回 None，行为与改动前一致。
            reservation = _begin_attempt(payload["messages"], model=model_name,
                                         source="local", max_output_tokens=max_tokens)
            try:
                resp = requests.post(f"{OLLAMA_API_BASE}/api/chat",
                                   headers=headers, json=payload, timeout=300,
                                   proxies=local_direct_proxies(OLLAMA_API_BASE))
                if resp.status_code != 200:
                    body = ""
                    try:
                        body = (resp.json() or {}).get("error") or ""
                    except Exception:  # noqa: BLE001 - 响应体不是 JSON 时只保留状态码
                        body = (resp.text or "")[:200]
                    raise _HTTPStatusError(body or f"HTTP {resp.status_code}",
                                           resp.status_code)
                data = resp.json()
                content = data.get("message", {}).get("content", "")
            except Exception as e:
                _note_attempt_failure(reservation, e)
                last_err = e
                msg = str(e).lower()
                # 提示词超长：降级只会更糟（更小上下文更放不下），直接失败
                if any(k in msg for k in _PROMPT_TOO_LONG_MSG):
                    print(f"    ✗ [{label}] 提示词超过num_ctx={num_ctx}长度：{e}")
                    return None
                # 资源不足类错误（显存/OOM/上下文容量）→ 立即降级到更小的档位
                if any(k in msg for k in _RESOURCE_ERR_MSG):
                    print(f"    ⚠ [{label}] num_ctx={num_ctx} 资源不足（{e}），自动降级上下文...")
                    break
                if attempt < 1:
                    time.sleep(2)
                else:
                    print(f"    ✗ Ollama调用失败[{label}] num_ctx={num_ctx}：{e}")
                    break
            else:
                # Ollama 无 usage 对象，token 统计在响应顶层；缺了就记 unknown。
                _settle_attempt(reservation, data, model=model_name,
                                http_status=resp.status_code,
                                input_key="prompt_eval_count",
                                output_key="eval_count")
                # Ollama 不返回精确token统计，用字符数估算（与原文一致）
                est_tokens = len(content) // 3
                tracker["total"] += est_tokens
                tracker["local_total"] += est_tokens
                tracker["calls"] += 1
                tracker["local_calls"] += 1
                return content
    print(f"    ✗ Ollama全部档位失败[{label}]：{last_err}")
    return None


# ======================== 云端API调用 ========================
def call_cloud(prompt, system, tracker, label, temp=0.7, max_tokens=3000):
    """调用DeepSeek云端API"""
    _stub = _model_stub(label, tracker)
    if _stub is not None:
        return _stub
    headers = {"Authorization": f"Bearer {DEEPSEEK_API_KEY}", "Content-Type": "application/json"}
    payload = {
        "model": DEEPSEEK_MODEL,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": prompt}],
        "temperature": temp,
        "max_tokens": max_tokens
    }
    # Generation calls default to one attempt; opt-in retries are explicitly bounded.
    attempts = max(1, min(3, int(os.getenv("ARTICLE_CLOUD_ATTEMPTS", "1"))))
    for attempt in range(attempts):
        reservation = _begin_attempt(payload["messages"], model=DEEPSEEK_MODEL,
                                     source="cloud", max_output_tokens=max_tokens)
        try:
            resp = requests.post(f"{DEEPSEEK_API_BASE}/chat/completions",
                               headers=headers, json=payload, timeout=180)
            if resp.status_code != 200:
                raise _HTTPStatusError(f"HTTP {resp.status_code}", resp.status_code)
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
        except Exception as e:
            _note_attempt_failure(reservation, e)
            if attempt < attempts - 1:
                time.sleep(3)
            else:
                print(f"    ✗ 云端调用失败[{label}]：{e}")
                return None
        else:
            tracker.setdefault('resolved_cloud_models', []).append(data.get('model') or 'not_returned')
            tracker.setdefault("cloud_finish_reasons", []).append(data["choices"][0].get("finish_reason"))
            usage = data.get("usage") or {}
            in_t = usage.get("prompt_tokens", 0)
            out_t = usage.get("completion_tokens", 0)
            # 有 usage 按实测结算；没有就记 unknown（保留预扣，不当成 0）。
            _settle_attempt(reservation, usage, model=DEEPSEEK_MODEL,
                            http_status=resp.status_code)
            tracker["total"] += in_t + out_t
            tracker["cloud_total"] += in_t + out_t
            tracker["calls"] += 1
            tracker["cloud_calls"] += 1
            return content


# ======================== 向量知识库检索 ========================
# 细分人群补充检索：大主题文章（如"青少年饮食"）需在内部章节覆盖细分人群，
# 主查询往往命中不足细分卡片，故按 sub_group 元数据精确拉取各细分人群卡片。
# 键为人群分组，值为该人群的细分人群标签（与知识库卡片 sub_group 字段对应）。
SUB_GROUP_LABELS = {
    "青少年": ["普通青少年", "体育特长生", "素食人群", "乳糖不耐受", "肥胖青少年", "睡眠运动指南"],
    # 预留：其他人群细分标签完善后在此扩展
    # "老年人": [...], "糖尿病患者": [...]
}

EVIDENCE_COLLECTIONS = ["kb_food", "kb_guide", "kb_crowd", "kb_literature"]
# 对外文章只允许证据库；kb_templates 仅作结构复用，不进入引用链路。

# 本地来源的 locator 只存在 registry（alias.metadata_json / source.locator），
# Chroma 元数据里没有。检索时按 document_id 回查，只读打开，不写库。
KB_REGISTRY_PATH = os.getenv(
    "KB_REGISTRY_PATH",
    os.path.join(AI_SERVICE_DIR, "knowledge", "governance", "registry.sqlite3"),
)


def _page_from_locator(locator):
    """local-pdf:xxx.pdf#p3 → 3；认不出返回空串（不猜页码）。"""
    match = re.search(r"#(?:page=)?p?(\d+)\s*$", str(locator or ""))
    return match.group(1) if match else ""


def _registry_locator_index(document_ids):
    """document_id → {locator, source_file, page}。只读，失败时返回空表并留诊断。"""
    import sqlite3

    wanted = sorted({str(i) for i in document_ids if i})
    report = {"path": KB_REGISTRY_PATH, "available": False,
              "requested": len(wanted), "matched": 0}
    if not wanted or not os.path.exists(KB_REGISTRY_PATH):
        return {}, report
    index = {}
    try:
        import pathlib

        uri = "file:{}?mode=ro".format(pathlib.Path(KB_REGISTRY_PATH).as_posix())
        con = sqlite3.connect(uri, uri=True)
        try:
            con.row_factory = sqlite3.Row
            marks = ",".join("?" for _ in wanted)
            rows = con.execute(
                "select a.document_id, a.metadata_json, s.locator as source_locator "
                "from alias a left join source s on s.source_id = a.source_id "
                f"where a.document_id in ({marks})",
                wanted,
            ).fetchall()
        finally:
            con.close()
    except Exception as exc:  # 读不到就退化为"无页码"，不阻断检索
        report["error"] = f"{type(exc).__name__}: {exc}"
        return {}, report
    for row in rows:
        try:
            meta = json.loads(row["metadata_json"] or "{}")
        except ValueError:
            meta = {}
        locator = str(meta.get("locator") or row["source_locator"] or "")
        source_file = str(meta.get("original_file") or "")
        if not locator and not source_file:
            continue
        web_excerpt = meta.get("verified_web_excerpt")
        entry = {
            "locator": locator,
            "source_file": source_file,
            "page": "" if isinstance(web_excerpt, dict) else _page_from_locator(locator),
        }
        if isinstance(web_excerpt, dict):
            entry["verified_web_excerpt"] = web_excerpt
        index.setdefault(str(row["document_id"]), entry)
    report["available"] = True
    report["matched"] = len(index)
    return index, report


def _content_fingerprint(text, size=3):
    """中文按字、英文按词取 n-gram 集合，用于判断两段内容是否近似重复。"""
    import unicodedata

    value = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text or "")))
    if not value:
        return set()
    grams = {value[i:i + size] for i in range(max(0, len(value) - size + 1))}
    return grams or {value}


def _near_duplicate(left, right, threshold=0.8):
    a, b = _content_fingerprint(left), _content_fingerprint(right)
    if not a or not b:
        return not a and not b
    return len(a & b) / len(a | b) >= threshold


def dedupe_cards(cards):
    """同标题只在内容近似重复时合并；同主题的不同数值事实逐条保留。

    标题去重原本会把同一文件的 14 条片段压成 1 张（数值表永远进不了稿）。
    这里区分两种"同名"：
      - 同一定义的重复表述（3-gram 高度重叠）→ 合并
      - 同主题的不同数值/条款事实 → 保留，逐条进入证据包
    """
    groups = {}
    order = []
    for card in cards:
        title = str(card.get("title") or "")
        key = title or f"__untitled_{len(order)}"
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(card)
    kept = []
    for key in order:
        bucket = sorted(groups[key], key=lambda c: -c.get("similarity", 0))
        representatives = []
        for card in bucket:
            duplicate_index = next(
                (index for index, rep in enumerate(representatives)
                 if _near_duplicate(rep.get("content"), card.get("content"))),
                None,
            )
            if duplicate_index is None:
                representatives.append(card)
            elif card.get("similarity", 0) > representatives[duplicate_index].get("similarity", 0):
                representatives[duplicate_index] = card
        kept.extend(representatives)
    return kept


def _article_scenario_gate(hits, topic, group):
    from services.scenario_applicability import apply_scenario_gate, fail_closed_hits, resolve_population_context

    try:
        population = resolve_population_context(
            declared_tags=[group] if group else [], source="article_group",
        )
        return apply_scenario_gate(hits, query=topic, population_context=population)
    except Exception as exc:
        return fail_closed_hits(hits, query=topic, reason=f"gate_error:{type(exc).__name__}")


def retrieve_from_kb(query, group, top_n=10, *, diagnostics=None, usage="public_citation"):
    """从ChromaDB检索知识卡片（主查询 + 细分人群补充检索，细分卡片优先）

    ``usage`` 默认 ``public_citation``：对外文章只能使用来源等级允许对外引用的知识。
    低等级/撤回知识在这里被挡掉，并写入 diagnostics["governance"] 供审计。
    """
    try:
        from vector.retriever import retriever
        from services.knowledge_policy import filter_hits
        from services import retrieval_contract as rc

        retrieval_diag = {}
        crowd_mapping = {
            "普通人": "普通人", "健身用户": "健身人群", "健身人群": "健身人群", "运动人群": "健身人群", "增肌人群": "健身人群", "孕妇": "孕妇",
            "青少年": "青少年", "老年人": "老年人", "糖尿病患者": "糖尿病患者"
        }
        target_crowd = crowd_mapping.get(group, None)

        results = retriever.hybrid_retrieve(
            query,
            top_k=top_n,
            target_crowd=target_crowd,
            collections=EVIDENCE_COLLECTIONS,
            usage=usage,
            diagnostics=retrieval_diag,
        )

        # 细分人群补充检索：按 sub_group 元数据精确拉取，确保细分章节素材充足
        sub_group_failed = []
        for sg_label in SUB_GROUP_LABELS.get(group, []):
            try:
                sg_docs = retriever.collection.get(
                    where={"sub_group": sg_label}, include=["documents", "metadatas"])
                docs = sg_docs.get("documents", []) or []
                metas = sg_docs.get("metadatas", []) or []
                ids = sg_docs.get("ids", []) or []
                for idx, (doc, meta) in enumerate(zip(docs, metas)):
                    item_meta = dict(meta or {})
                    item_meta["_collection"] = "kb_guide"
                    if idx < len(ids):
                        item_meta["_document_id"] = ids[idx]
                    results.append({
                        "content": doc,
                        "similarity": 0.99,
                        "metadata": item_meta,
                        "_collection": "kb_guide",
                        "_id": ids[idx] if idx < len(ids) else "",
                    })
            except Exception as exc:
                sub_group_failed.append(f"{sg_label}:{type(exc).__name__}")
                continue

        # 补充检索结果可能绕过向量链路的治理过滤，这里统一再过一遍。
        raw_count = len(results)
        results, governance = filter_hits(results, usage=usage)

        # 场景适用性门禁：检索之后、写作生成之前。规则覆盖试点和已核旧文档 ID。
        # group 是文章目标人群（服务端声明），作为可信人群上下文。
        # 其他证据不命中规则，原样保留。
        results, scenario_gate = _article_scenario_gate(results, query, group)
        retrieval_diag["scenario_gate"] = scenario_gate
        if diagnostics is not None:
            diagnostics["scenario_gate"] = scenario_gate

        # locator 只在 registry 里，Chroma 没有；按 document_id 回查，供后续引用带页码。
        locator_index, locator_report = _registry_locator_index(
            [r.get("_id") or (r.get("metadata") or {}).get("_document_id") for r in results]
        )

        cards = []
        seen_card_ids = set()
        for r in results:
            meta = r.get("metadata", {})
            # 从文档内容中解析原文标题（文档格式：【标题】xxx\n内容...）
            content = r.get("content", "")
            orig_title_m = re.match(r"【标题】(.+?)(?:\n|$)", content)
            orig_title = orig_title_m.group(1).strip() if orig_title_m else ""
            document_id = r.get("_id") or meta.get("_document_id", "")
            local_meta = locator_index.get(str(document_id), {})
            governance_fields = {
                "document_id": document_id,
                "source_tier": r.get("source_tier") or meta.get("source_tier", ""),
                "allowed_usages": r.get("allowed_usages", []),
                # 缺失时留空：不按文件名猜页码。
                "locator": local_meta.get("locator", ""),
                "source_file": local_meta.get("source_file", ""),
                "page": local_meta.get("page", ""),
            }
            if "verified_web_excerpt" in local_meta:
                governance_fields["verified_web_excerpt"] = local_meta["verified_web_excerpt"]
            # 只取有card_id的（即我们导入的知识卡片）
            if meta.get("card_id"):
                cid = meta.get("card_id", "")
                if cid and cid in seen_card_ids:
                    continue
                if cid:
                    seen_card_ids.add(cid)
                cards.append({
                    "card_id": cid,
                    "title": meta.get("topic", "") or orig_title or content[:50],
                    "content": content,
                    "group": meta.get("group", ""),
                    "sub_group": meta.get("sub_group", ""),   # 细分人群标签（如：体育特长生/素食人群/乳糖不耐受）
                    "source_channel": meta.get("source_channel", ""),   # 来源渠道：PubMed/官方指南
                    "source_type": meta.get("source_type", "向量知识库"),  # 来源类型
                    "orig_title": orig_title,                          # 原文标题（文献真实标题）
                    "journal": meta.get("journal", ""),                # 期刊/指南名
                    "authors": meta.get("authors", ""),
                    "pubdate": meta.get("pubdate", ""),
                    "source_url": meta.get("source_url", ""),          # 原文链接（可溯源）
                    "ingest_time": meta.get("ingest_time", ""),        # 入库时间
                    "similarity": r.get("similarity", 0),
                    **governance_fields,
                })
            else:
                # 旧数据也保留（来源取meta.source，如"中国居民膳食指南2022"）
                cards.append({
                    "card_id": document_id or ("legacy:" + fingerprint({"source": meta.get("source", ""), "content": content})),
                    "title": meta.get("source", ""),
                    "content": content,
                    "group": "",
                    "sub_group": meta.get("sub_group", ""),
                    "source_channel": meta.get("source", "本地知识库"),
                    "source_type": "向量知识库",
                    "orig_title": orig_title,
                    "journal": meta.get("source", ""),
                    "authors": "",
                    "pubdate": "",
                    "source_url": meta.get("source_url", ""),
                    "ingest_time": meta.get("ingest_time", ""),
                    "similarity": r.get("similarity", 0),
                    **governance_fields,
                })

        # 同标题合并只在内容近似重复时发生；同一文件的不同片段/数值表逐条保留。
        allowed_cards = [card for card in cards if web_excerpt_applies_to(card, group)]
        if diagnostics is not None:
            diagnostics["web_excerpt_scope_withheld"] = len(cards) - len(allowed_cards)
        cards = allowed_cards
        dedup_before = len(cards)
        cards = dedupe_cards(cards)

        # 通用与细分卡片交错排序：主体素材（通用）与细分章节素材（细分）均衡进入Stage1
        # 模式：通用2张 + 细分2张 交替，保证"大主题为主 + 细分章节为辅"的素材结构
        general = [c for c in cards if not c.get("sub_group")]
        subs = [c for c in cards if c.get("sub_group")]
        general.sort(key=lambda c: -c.get("similarity", 0))
        subs.sort(key=lambda c: -c.get("similarity", 0))
        merged = []
        gi, si = 0, 0
        while gi < len(general) and si < len(subs):
            merged.append(general[gi]); gi += 1
            if gi < len(general):
                merged.append(general[gi]); gi += 1
            merged.append(subs[si]); si += 1
        merged.extend(general[gi:])
        merged.extend(subs[si:])
        selected = merged[:top_n * 2]

        if diagnostics is not None:
            upstream_status = retrieval_diag.get("status")
            upstream_raw = int(retrieval_diag.get("raw_hits", 0) or 0)
            status = rc.decide_status(
                raw_hits=max(raw_count, upstream_raw),
                kept_hits=len(selected),
                upstream_status=upstream_status,
            )
            if sub_group_failed and status == rc.STATUS_OK:
                status = rc.STATUS_PARTIAL_FAILURE
            diagnostics.update(
                status=status,
                returned=len(selected),
                governance={"hybrid": retrieval_diag.get("governance"), "final": governance},
                retrieval=retrieval_diag,
                sub_group_failed=sub_group_failed,
                locator=locator_report,
                dedup={"before": dedup_before, "after": len(cards)},
            )
        return selected
    except Exception as e:
        from services import retrieval_contract as rc

        if diagnostics is not None:
            diagnostics.update(rc.classify_exception(e))
            diagnostics["returned"] = 0
        print(f"  ✗ 知识库检索失败：{e}")
        return []


# ======================== 文献联网搜索（多源回退） ========================
# 搜索链：PubMed → Europe-PMC → Semantic Scholar → Crossref
#   - 任一源请求失败（国内网络对 NCBI 常超时，且旧代码 except: return [] 静默吞异常）
#     自动切换到下一源，避免"联网文献恒为 0"导致 Stage2 无 PMID 白名单可用
#   - 每个源返回 (items, ok, error)：ok=False=网络不可达可切源；ok=True=API已响应
#   - 统一文献结构含 pmid/doi 字段：有 PMID 用 PMID 溯源；无 PMID 保留 DOI，禁止模型编造 PMID
_LIT_TIMEOUT = (5, 15)     # (连接超时, 读取超秒)；Europe-PMC core 负载大，读取放宽到 15s
_LIT_HEADERS = {"User-Agent": "HealthAssistant/1.0 (mailto:health-assistant@local)"}
LITERATURE_SOURCES = ["PubMed", "Europe-PMC", "Semantic Scholar", "Crossref"]

# 按人群的默认检索关键词（单一事实源：CLI 与 HTTP 入口共用）。
# 背景：HTTP 入口（/api/v1/articles/mother-draft）早期不传 keywords 时
# pubmed_keywords=[] → Stage 0.5 的 for 循环一次都不跑 → 联网文献恒为 0，
# 而日志还打印"全部网络不可达"误导排查方向（2026-10-23 实证定位）。
DEFAULT_KEYWORDS_BY_GROUP = {
    "普通人": ["balanced diet general population health", "dietary guidelines chronic disease prevention"],
    "健身用户": ["protein intake resistance training muscle", "sports nutrition supplementation recovery"],
    "孕妇": ["prenatal nutrition pregnancy outcomes", "folic acid iron supplementation pregnancy"],
    "青少年": ["calcium supplementation adolescent height growth", "adolescent bone development calcium vitamin D"],
    "老年人": ["elderly protein intake sarcopenia prevention", "elderly nutrition bone health calcium vitamin D"],
    "糖尿病患者": ["diabetes diet glycemic control", "type 2 diabetes meal plan blood glucose"],
}


def resolve_pubmed_keywords(group, pubmed_keywords):
    """ keywords 为空时按人群取默认映射（HTTP 入口兜底，与 CLI 同一事实源）。
    返回 (keywords, used_default)。"""
    if pubmed_keywords:
        return list(pubmed_keywords), False
    from local_fallback_engine import canonical_crowd
    canonical = canonical_crowd(group)
    lookup = {"健身": "健身用户", "老年": "老年人", "糖尿病": "糖尿病患者"}.get(canonical, canonical)
    return list(DEFAULT_KEYWORDS_BY_GROUP.get(lookup, DEFAULT_KEYWORDS_BY_GROUP["普通人"])), True


def _fetch_json(url, params, timeout=_LIT_TIMEOUT, headers=None):
    """GET 请求并解析 JSON。返回 (data, error)；error=None 表示成功。

    健壮性（2026-10-23）：
      1. timeout 为 (连接, 读取) 元组——NCBI/EBI 境外源读取慢，单值 10s 常误杀；
      2. 瞬时失败（超时/连接reset）重试一次；
      3. 环境代理失效时自动回退直连（沙箱/办公网代理可能已死，
         requests 默认 trust_env 会照死代理撞，连接错误 except 得住但四源全灭）。
    """
    last_err = None
    for attempt in range(2):
        for trust_env in (True, False):
            try:
                with requests.Session() as s:
                    s.trust_env = trust_env
                    resp = s.get(url, params=params, timeout=timeout,
                                 headers=headers or _LIT_HEADERS)
                if resp.status_code != 200:
                    return None, f"HTTP {resp.status_code}"
                return resp.json(), None
            except Exception as e:
                last_err = f"{type(e).__name__}: {e}"
                # 只在"配了环境代理"时才值得回退直连；没配代理时两条路径等价，白等一轮
                if trust_env and _has_env_proxy():
                    continue
                break
        if attempt < 1:
            time.sleep(1)
    return None, last_err or "unknown"


def _has_env_proxy():
    return bool(os.environ.get("HTTP_PROXY") or os.environ.get("HTTPS_PROXY")
                or os.environ.get("http_proxy") or os.environ.get("https_proxy"))


def _normalize_literature(id_, title, authors, journal, pubdate, content,
                          source_api, pmid="", doi="", url=""):
    """统一文献素材结构，补齐 pmid/doi 字段便于 PMID 白名单与溯源。"""
    if not pmid and id_.startswith("PMID_"):
        pmid = id_[5:]
    if not doi and id_.startswith("DOI_"):
        doi = id_[4:]
    return {
        "id": id_, "pmid": pmid, "doi": doi,
        "title": title or "", "authors": authors or "",
        "journal": journal or "", "pubdate": str(pubdate or ""),
        "content": content or "", "source_api": source_api,
        "source_channel": source_api, "url": url or "",
    }


def search_pubmed_online(keyword, max_results=4, exclude_ids=None):
    """PubMed E-utilities（主源）：esearch + esummary 两跳即返回。
    此接口仅返回题录元数据，不伪造摘要；生成证据选择器会继续回退至含摘要的来源。"""
    data, err = _fetch_json(
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
        {"db": "pubmed", "term": keyword, "retmax": max_results,
         "retmode": "json", "sort": "relevance"})
    if err:
        return [], False, f"PubMed不可达（{err}）"
    pmids = data.get("esearchresult", {}).get("idlist", []) or []
    if not pmids:
        return [], True, "无结果"
    sdata, serr = _fetch_json(
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi",
        {"db": "pubmed", "id": ",".join(pmids), "retmode": "json"})
    if serr:
        return [], False, f"PubMed esummary失败（{serr}）"
    result = sdata.get("result", {}) or {}
    items = []
    for pmid in pmids:
        a = result.get(pmid, {}) or {}
        title = a.get("title", "")
        if not title:
            continue
        authors = ", ".join([x.get("name", "") for x in (a.get("authors") or [])[:3]])
        items.append(_normalize_literature(
            id_=f"PMID_{pmid}", pmid=pmid, title=title, authors=authors,
            journal=a.get("fulljournalname", ""),
            pubdate=(a.get("pubdate") or "")[:4],
            content="",
            source_api="PubMed",
            url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"))
    return items, True, None


def search_europepmc_online(keyword, max_results=4, exclude_ids=None):
    """Europe-PMC REST API（回退源1）：单请求即返回摘要+期刊，命中即含真实 PMID。"""
    data, err = _fetch_json(
        "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
        {"query": keyword, "format": "json", "pageSize": max_results,
         "resultType": "core", "sort": "P_PDATE_D desc"})
    if err:
        return [], False, f"Europe-PMC不可达（{err}）"
    hits = data.get("resultList", {}).get("result", []) or []
    items = []
    for r in hits:
        pmid = r.get("pmid") or (r.get("id", "") if r.get("source") == "MED" else "")
        if not pmid:
            continue
        jinfo = r.get("journalInfo", {}) or {}
        journal = (jinfo.get("journal", {}) or {}).get("title", "")
        abstract = r.get("abstractText", "") or ""
        items.append(_normalize_literature(
            id_=f"PMID_{pmid}", pmid=pmid, title=r.get("title", ""),
            authors=r.get("authorString", "")[:150], journal=journal,
            pubdate=str(r.get("pubYear", "") or ""), content=abstract,
            source_api="Europe-PMC", doi=r.get("doi") or "", url=f"https://europepmc.org/article/MED/{pmid}"))
    return items, True, None


def search_semanticscholar_online(keyword, max_results=4, exclude_ids=None):
    """Semantic Scholar Graph API（回退源2）：externalIds 含 PubMed 编号时直接作为 PMID。"""
    data, err = _fetch_json(
        "https://api.semanticscholar.org/graph/v1/paper/search",
        {"query": keyword, "limit": max_results,
         "fields": "title,year,venue,authors,abstract,externalIds,tldr"},
        timeout=12)
    if err:
        return [], False, f"Semantic Scholar不可达（{err}）"
    items = []
    for p in data.get("data", []) or []:
        title = p.get("title", "") or ""
        if not title:
            continue
        ext = p.get("externalIds", {}) or {}
        pmid, doi = ext.get("PubMed", "") or "", ext.get("DOI", "") or ""
        if not pmid and not doi:
            continue  # 无 PMID/DOI 的文献无法溯源，丢弃
        tldr = p.get("tldr") or {}
        abstract = p.get("abstract") or tldr.get("text") or ""
        authors = ", ".join([a.get("name", "") for a in (p.get("authors") or [])[:3]])
        if pmid:
            lid, url = f"PMID_{pmid}", f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"
        else:
            lid, url = f"DOI_{doi}", f"https://doi.org/{doi}"
        items.append(_normalize_literature(
            id_=lid, pmid=pmid, doi=doi, title=title, authors=authors,
            journal=p.get("venue", "") or "", pubdate=str(p.get("year", "") or ""),
            content=abstract, source_api="Semantic Scholar", url=url))
    return items, True, None


def _doi_to_pmid(doi):
    """用 Europe-PMC 将 Crossref 的 DOI 解析为 PMID（解析失败返回空串，保留 DOI 溯源）。"""
    data, err = _fetch_json(
        "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
        {"query": f'DOI:"{doi}" AND SRC:MED', "format": "json", "pageSize": 1},
        timeout=8)
    if err:
        return ""
    hits = data.get("resultList", {}).get("result", []) or []
    return (hits[0].get("pmid", "") or "") if hits else ""


def search_crossref_online(keyword, max_results=4, exclude_ids=None):
    """Crossref REST API（回退源3）：仅含 DOI，逐条尝试解析为 PMID，失败保留 DOI 溯源。"""
    data, err = _fetch_json(
        "https://api.crossref.org/works",
        {"query": keyword, "rows": max_results,
         "select": "DOI,title,author,container-title,issued,abstract,type"})
    if err:
        return [], False, f"Crossref不可达（{err}）"
    items = []
    for it in data.get("message", {}).get("items", []) or []:
        title = (it.get("title") or [""])[0]
        doi = it.get("DOI", "") or ""
        if not title or not doi:
            continue
        journal = (it.get("container-title") or [""])[0]
        year = ""
        dp = ((it.get("issued", {}) or {}).get("date-parts") or [])
        if dp and dp[0]:
            year = str(dp[0][0])
        authors = ", ".join([
            " ".join(x for x in (a.get("given", ""), a.get("family", "")) if x)
            for a in (it.get("author") or [])[:3]])
        abstract = re.sub(r"<[^>]+>", " ", it.get("abstract", "") or "").strip()
        pmid = _doi_to_pmid(doi)
        items.append(_normalize_literature(
            id_=f"PMID_{pmid}" if pmid else f"DOI_{doi}", pmid=pmid, doi=doi,
            title=title, authors=authors, journal=journal, pubdate=year,
            content=abstract, source_api="Crossref",
            url=f"https://doi.org/{doi}"))
        time.sleep(0.3)
    return items, True, None


def search_literature_online(keyword, max_results=3, exclude_ids=None, *, diagnostics=None):
    """多源回退联网搜索（PubMed → Europe-PMC → Semantic Scholar → Crossref）。
    任一源网络不可达即切下一源；首个命中的源返回其文献（避免多源噪声）。
    返回 (results, used_source)；used_source 为空表示全部不可达/无结果。"""
    exclude_ids = exclude_ids or set()
    attempts = []
    if diagnostics is not None:diagnostics.update(status="searching", attempts=attempts)
    chain = [
        ("PubMed", search_pubmed_online),
        ("Europe-PMC", search_europepmc_online),
        ("Semantic Scholar", search_semanticscholar_online),
        ("Crossref", search_crossref_online),
    ]
    results, seen_pmids, seen_dois, seen_titles = [], set(), set(), set()
    for src_name, fn in chain:
        items, ok, error = fn(keyword, max_results=max_results, exclude_ids=exclude_ids)
        if not ok:
            attempts.append({"source":src_name,"status":"unavailable"})
            print(f"    ⚠ [{src_name}] {error}，切换下一源")
            continue
        if not items:
            attempts.append({"source":src_name,"status":"no_results"})
            print(f"    - [{src_name}] 无相关文献")
            continue
        metadata_count = len(items)
        items = [item for item in items if not literature_content_issue(item)]
        if not items:
            attempts.append({"source":src_name,"status":"metadata_only_or_insufficient","records":metadata_count})
            print(f"    - [{src_name}] {metadata_count}篇仅题录/内容不足，继续查找摘要来源")
            continue
        print(f"    ✓ [{src_name}] 有内容的材料 {len(items)} 篇（内容筛查不代表医学审核）")
        added = 0
        for it in items:
            pmid, doi, title = it.get("pmid", ""), it.get("doi", ""), (it.get("title") or "").strip()
            if (pmid and pmid in seen_pmids) or (not pmid and doi and doi in seen_dois) \
               or (not pmid and not doi and title and title in seen_titles):
                continue
            if pmid:
                seen_pmids.add(pmid)
            if doi:
                seen_dois.add(doi)
            if title:
                seen_titles.add(title)
            results.append(it)
            added += 1
        attempts.append({"source":src_name,"status":"selected" if added else "duplicates_only","records":added})
        if added > 0:
            if diagnostics is not None:diagnostics.update(status='ok', selected_source=src_name, fallback_used=len(attempts)>1)
            return results, src_name
        time.sleep(0.5)
    if diagnostics is not None:diagnostics["status"] = "unavailable" if attempts and all(a["status"]=="unavailable" for a in attempts) else "no_usable_content"
    return results, ""


def supplement_core_evidence(records, topic, audience):
    ledger=build_claim_ledger(records,topic,audience)
    missing=[claim['source_pmid'] for claim in ledger['claims'] if claim['binding_status']=='missing_fragment']
    report={'requested_pmids':missing,'status':'not_needed','added':0,'medical_review_complete':False}
    if not missing:return records,report
    query='('+' OR '.join('EXT_ID:'+pmid for pmid in missing)+') AND SRC:MED'
    payload,error=_fetch_json('https://www.ebi.ac.uk/europepmc/webservices/rest/search',
        {'query':query,'format':'json','pageSize':len(missing),'resultType':'core'})
    if error:report['status']='unavailable';return records,report
    extra=[]
    for item in (payload.get('resultList',{}).get('result',[]) or []):
        pmid=str(item.get('pmid') or '')
        if pmid not in missing:continue
        row=_normalize_literature('PMID_'+pmid,item.get('title',''),item.get('authorString','')[:150],
            ((item.get('journalInfo') or {}).get('journal') or {}).get('title',''),item.get('pubYear',''),
            item.get('abstractText') or '', 'Europe-PMC exact core lookup',pmid=pmid,doi=item.get('doi',''),
            url='https://pubmed.ncbi.nlm.nih.gov/'+pmid+'/')
        if not literature_content_issue(row):extra.append(row)
    report.update(status='added' if extra else 'no_usable_content',added=len(extra))
    return records+extra,report


# ======================== Europe-PMC PMID二次校验（医学专项第二层校验）========================
def verify_pmid_europepmc(pmid):
    """
    通过Europe-PMC API二次校验PMID真实性（第二层校验）。
    聚合PubMed、预印本medRxiv、临床试验数据，兼容PMID/DOI检索。
    返回：True=真实文献 / False=无效 / None=网络失败（不阻断流程）
    """
    try:
        resp = requests.get(
            "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
            params={"query": f"EXT_ID:{pmid} AND SRC:MED", "format": "json", "pageSize": 1},
            timeout=10
        )
        data = resp.json()
        return data.get("hitCount", 0) > 0
    except Exception as e:
        print(f"    ⚠ Europe-PMC校验网络异常（PMID:{pmid}）：{e}")
        return None


def verify_pmids_in_article(article, verified_pmids_set):
    """
    扫描文章中所有PMID编号，双重校验真实性（方案A+Europe-PMC第二层）：
    第一层：是否在PubMed API已获取的PMID集合中（白名单）
    第二层：不在白名单中的，通过Europe-PMC复核（兼容预印本medRxiv、临床试验）
    两层都校验失败 = 大模型幻觉，自动从参考文献剔除
    """
    # 提取文章中所有PMID编号
    found_pmids = set(re.findall(r'PMID[:_]?\s*(\d{6,9})', article))
    if not found_pmids:
        return article, {"total": 0, "verified": 0, "fake": [], "cleaned": False, "second_check": 0}

    # 第一层：白名单校验（PubMed API已获取的PMID）
    confirmed_pmids = set()
    unconfirmed_pmids = []
    for p in found_pmids:
        if p in verified_pmids_set:
            confirmed_pmids.add(p)
        else:
            unconfirmed_pmids.append(p)

    # 第二层：Europe-PMC复核未确认的PMID（双重排查虚假编号）
    verified_count = len(confirmed_pmids)
    second_check_count = 0
    for p in unconfirmed_pmids:
        second_check_count += 1
        result = verify_pmid_europepmc(p)
        if result is True:
            confirmed_pmids.add(p)
            print(f"  ✓ Europe-PMC复核通过（第二层校验）：PMID:{p}")
        elif result is None:
            # 网络失败，保守放行（进入参考列表但标记待人工核查）
            confirmed_pmids.add(p)
            print(f"  ⚠ Europe-PMC网络失败，PMID:{p} 暂放行待人工核查")

    fake_pmids = [p for p in found_pmids if p not in confirmed_pmids]
    verified_count = len(found_pmids) - len(fake_pmids)

    cleaned_article = article
    if fake_pmids:
        print(f"  ⚠ 发现{len(fake_pmids)}个虚假PMID（大模型幻觉）：PMID_{', PMID_'.join(fake_pmids[:5])}")
        # 从参考文献列表中剔除虚假PMID行
        lines = cleaned_article.split('\n')
        cleaned_lines = []
        for line in lines:
            # 如果该行包含虚假PMID，跳过
            if any(f"PMID_{p}" in line or f"PMID:{p}" in line or f"PMID:{p}" in line for p in fake_pmids):
                print(f"    剔除虚假文献：{line.strip()[:60]}...")
                continue
            cleaned_lines.append(line)
        cleaned_article = '\n'.join(cleaned_lines)

    return cleaned_article, {"total": len(found_pmids), "verified": verified_count,
                              "fake": fake_pmids, "cleaned": len(fake_pmids) > 0,
                              "second_check": second_check_count}


# ======================== 清理占位标记（方案C：参考文献标准化）========================
def clean_placeholders(article):
    """清除[待扩展]等占位标记，替换为实际内容提示或直接移除"""
    placeholders = ['[待扩展]', '【待扩展】', '[待补充]', '【待补充】', '[TODO]', '【TODO】']
    cleaned = article
    for ph in placeholders:
        if ph in cleaned:
            print(f"  清理占位标记：{ph}")
            cleaned = cleaned.replace(ph, '（详见下方深度拓展）')
    return cleaned


# ======================== 参考文献编号（联网 + 本地同一序列）========================
def _web_ref_id(material):
    if material.get("pmid"):
        return f"PMID:{material['pmid']}"
    if material.get("doi"):
        return f"DOI:{material['doi']}"
    if material.get("url"):
        return f"URL:{material['url']}"
    return str(material.get("id") or "")


def build_citation_slots(web_materials, local_cards):
    """把本次可用来源排成唯一编号序列：先联网素材，再本地来源。

    本地来源只有同时满足"允许对外引用 + 有 locator + 有正文"才占编号；
    缺失 locator 的一律不编号——宁可不出现在引用里，也不能给出假页码。
    """
    slots = []
    for material in web_materials or []:
        ref_id = _web_ref_id(material)
        if not ref_id:
            continue  # 无 PMID/DOI/URL/ID 的来源无法在参考文献里定位
        slots.append({"n": len(slots) + 1, "kind": "web", "ref_id": ref_id,
                      "record": material})
    for card in local_cards or []:
        if "public_citation" not in (card.get("allowed_usages") or []):
            continue
        if not card.get("locator") or not str(card.get("content") or "").strip():
            continue
        if local_article_content_issue(card):
            continue
        local_id = str(card.get("document_id") or card.get("card_id") or "")
        if not local_id:
            continue
        slots.append({"n": len(slots) + 1, "kind": "local",
                      "ref_id": f"LOCAL:{local_id}", "record": card})
    return slots


def render_reference(slot):
    """本地条目使用已登记的定位和可机读的 LOCAL/document 标识。"""
    record = slot["record"]
    n = slot["n"]
    if slot["kind"] == "web":
        authors = record.get("authors") or "Unknown"
        title = record.get("title", "")
        journal = record.get("journal", "")
        pubdate = record.get("pubdate", "")
        line = f"[{n}] {authors}. {title}. {journal}. {pubdate}. {slot['ref_id']}"
        return line
    title = record.get("title") or record.get("source_file") or "本地来源"
    authors = str(record.get("authors") or "")
    if not authors or authors == title:
        channel = str(record.get("source_channel") or "")
        authors = channel if channel and channel != title else "本地知识库"
    year = str(record.get("pubdate") or "")[:4]
    parts = [f"[{n}] {authors}. {title}"]
    if year:
        parts.append(year)
    if record.get("source_file"):
        parts.append(f"本地文件: {record['source_file']}")
    if record.get("page"):
        parts.append(f"第{record['page']}页")
    parts.append(f"LOCATOR:{record.get('locator')}")
    parts.append(f"[{slot['ref_id']}]")
    return ". ".join(parts[:2]) + ". " + " ".join(parts[2:])


def standardize_references(article, web_materials, slots=None):
    """将参考文献统一为标准格式，确保所有来源可溯源。

    ``slots`` 存在时按同一编号序列重建：正文引用到的编号才进 REF_LIST，
    本地来源与联网素材使用同一套 [n]；未被引用的条目不写入。
    ``slots`` 为空时保持旧行为（仅补联网文献），供历史调用方与测试使用。
    """
    # 找到参考文献区块
    ref_match = re.search(r'【#REF_LIST#】(.*?)(?:【#|$)', article, re.DOTALL)
    if not ref_match:
        return article

    ref_section = ref_match.group(1)
    lines = ref_section.strip().split('\n')

    # 收集所有真实可溯源的参考文献
    ref_items = []
    for line in lines:
        line = line.strip()
        if not line or line.startswith('【#'):
            continue
        # 保留有效参考文献行（有序号开头）
        if re.match(r'^\[\d+\]', line):
            ref_items.append(line)

    if slots:
        body = article[:ref_match.start()]
        cited = {int(value) for value in re.findall(r'[\[［【]\s*(\d{1,3})\s*[\]］】]', body)}
        by_number = {slot["n"]: slot for slot in slots}
        rebuilt = [render_reference(by_number[number]) for number in sorted(cited)
                   if number in by_number]
        if not rebuilt:
            # 没有任何编号引用时不改写，交给闸门5/校验按原稿处理。
            return article
        new_ref = "【#REF_LIST#】\n" + "\n".join(rebuilt) + "\n"
        return article[:ref_match.start()] + new_ref + article[ref_match.end():]

    # 补充联网文献的标准引用格式（APA医学格式）
    # 有 PMID 用 PMID 溯源；无 PMID（如 Crossref 仅 DOI）用 DOI 溯源，不再错误地写成 PMID:DOI_xxx
    for m in web_materials:
        pmid_num = m.get("pmid", "")
        doi = m.get("doi", "")
        authors = m.get("authors", "Unknown")
        title = m.get("title", "")
        journal = m.get("journal", "")
        pubdate = m.get("pubdate", "")
        if pmid_num:
            ref_line = f"[{len(ref_items)+1}] {authors}. {title}. {journal}. {pubdate}. PMID:{pmid_num}"
            dup_key = f"PMID:{pmid_num}"
        elif doi:
            ref_line = f"[{len(ref_items)+1}] {authors}. {title}. {journal}. {pubdate}. DOI:{doi}"
            dup_key = f"DOI:{doi}"
        else:
            continue

        # 检查是否已存在相同PMID/DOI
        if not any(dup_key in r for r in ref_items):
            ref_items.append(ref_line)

    # 重建参考文献区块
    new_ref = "【#REF_LIST#】\n" + "\n".join(ref_items) + "\n"
    article = article[:ref_match.start()] + new_ref + article[ref_match.end():]

    return article


def local_citation_audit(article, slots):
    """终稿里本地来源是否真的进了编号引用（不是看代码，是看生成结果）。"""
    body, sep, ref_text = article.partition("【#REF_LIST#】")
    cited = {int(value) for value in re.findall(r'[\[［【]\s*(\d{1,3})\s*[\]］】]', body)}
    ref_lines = {}
    for number, text in re.findall(r"^\[(\d+)\]([^\n]*)", ref_text, re.M):
        ref_lines[int(number)] = text
    local_slots = {slot["n"]: slot for slot in slots if slot["kind"] == "local"}
    entries = []
    for number, text in ref_lines.items():
        if "LOCAL:" not in text:
            continue
        entries.append({
            "reference": number,
            "cited_in_body": number in cited,
            "has_file": "本地文件:" in text,
            "page": (re.search(r"第\s*(\d+)\s*页", text).group(1)
                     if re.search(r"第\s*(\d+)\s*页", text) else ""),
            "text": f"[{number}]{text}",
        })
    return {
        "local_slots": len(local_slots),
        "local_reference_entries": len(entries),
        "local_references_cited": sum(1 for item in entries if item["cited_in_body"]),
        "entries_with_page": sum(1 for item in entries if item["page"]),
        "entries_with_file": sum(1 for item in entries if item["has_file"]),
        "entries": entries,
    }


# ======================== 闸门2：主题相关性强制过滤 ========================
# 人群级过滤配置（可扩展）
GATE2_CONFIG = {
    "青少年": {
        "required_keywords": ["calcium", "bone", "height", "growth", "vitamin d", "adolescent",
                              "bone mass", "peak bone", "dairy", "vitamin-d", "calcium intake"],
        "required_hits": 2,                    # 标题/摘要至少命中 N 个关键词
        "exclude_topics": ["genetic", "syndrome", "infant", "infancy", "pregnant", "pregnancy",
                           "elderly", "geriatric", "menopause", "postmenopaus", "premenopaus",
                           "congenital", "hereditary", "mutation", "disorder", "disease"],
        "population_terms": ["adolescent", "children", "school-age", "school aged", "schoolchild",
                             "teen", "youth", "child", "adolescents", "pediatric"],
        "exclude_population": ["infant", "newborn", "pregnant", "elderly", "geriatric",
                               "postmenopaus", "premenopaus", "older adult"],
    },
    "默认": {
        "required_keywords": [],
        "required_hits": 0,
        "exclude_topics": ["genetic", "syndrome", "congenital", "hereditary", "mutation"],
        "population_terms": [],
        "exclude_population": [],
    },
}


def gate2_topic_filter(web_materials, group, topic=""):
    """
    闸门2：主题相关性强制过滤（文献级）。
    只保留与目标人群+主题强相关的文献，自动丢弃：
      - 遗传病/罕见病/综合征主题
      - 婴幼儿/孕妇/中老年等非目标人群
    要求标题或摘要命中人群词 + 主题关键词。
    返回过滤后的文献列表和剔除记录。
    """
    web_materials, topic_report = filter_for_article(web_materials, topic, group)
    cfg = GATE2_CONFIG.get(group, GATE2_CONFIG["默认"])
    kept = []
    dropped = list(topic_report["dropped"])

    for m in web_materials:
        title = m.get("title", "") or ""
        content = m.get("content", "") or ""
        full_text = (title + " " + content).lower()

        # ① 主题黑名单：命中即丢弃（遗传病、非目标人群）
        hit_exclude = [kw for kw in cfg["exclude_topics"] if kw in full_text]
        if hit_exclude:
            dropped.append({"id": m.get("id", ""), "title": title,
                            "reason": f"命中主题黑名单: {hit_exclude[:2]}"})
            continue

        # ② 人群筛选：标题/摘要中出现目标人群词才保留
        hit_pop = [kw for kw in cfg["population_terms"] if kw in full_text]
        if cfg["population_terms"] and not hit_pop:
            dropped.append({"id": m.get("id", ""), "title": title,
                            "reason": "摘要无目标人群特征词"})
            continue

        # ③ 关键词匹配：命中 required_hits 个主题关键词
        hit_kw = [kw for kw in cfg["required_keywords"] if kw in full_text]
        if cfg["required_keywords"] and len(hit_kw) < cfg["required_hits"]:
            dropped.append({"id": m.get("id", ""), "title": title,
                            "reason": f"主题关键词命中不足({len(hit_kw)}/{cfg['required_hits']}): {hit_kw}"})
            continue

        kept.append(m)

    return kept, dropped


# ======================== 闸门3：本地知识库预处理 ========================
def gate3_kb_preprocess(kb_cards, group):
    """
    闸门3：本地知识库预处理。
    1. 批量去重：按标题分组，仅在内容近似重复时合并（不同数值事实保留）
    2. 内容筛查：删除遗传病/孕期营养等与目标人群无关的卡片
    3. 返回预处理后的卡片和统计
    """
    cfg = GATE2_CONFIG.get(group, GATE2_CONFIG["默认"])

    # ① 批量去重（按 title 分组 + 内容近似度判断）
    #    只合并"同一定义的重复"，同主题不同数值事实必须分别保留，
    #    否则同一文件的数值表会被定义页挤掉。
    deduped = dedupe_cards([c for c in kb_cards if c.get("title") or c.get("content")])

    # ② 内容筛查：排除遗传病/综合征/婴儿等无关卡片
    # 人群自适应：目标人群自身的营养主题不剔除（孕妇保留孕期/哺乳，老年人保留老年/绝经）
    screened = []
    dropped_titles = []
    exclude_words = ["遗传病", "基因突变", "综合征", "新生儿", "婴儿"]
    if cfg["exclude_topics"]:
        exclude_words.extend(cfg["exclude_topics"])
    if group in ("孕妇", "孕早期", "孕中期", "孕晚期"):
        exclude_words = [w for w in exclude_words if w not in ("孕期", "孕妇", "哺乳")]
    if group in ("老年人", "老年"):
        exclude_words = [w for w in exclude_words if w not in ("老年", "绝经")]
    for c in deduped:
        title = c.get("title", "") or ""
        content = c.get("content", "") or ""
        text = title + " " + content
        if any(w in text for w in exclude_words):
            dropped_titles.append(title)
            continue
        screened.append(c)

    return screened, {
        "original": len(kb_cards),
        "after_dedup": len(deduped),
        "after_screen": len(screened),
        "dropped": dropped_titles,
    }


# ======================== 闸门4：Stage1 截断检测与自动重生成 ========================
def gate4_check_truncation(framework):
    """
    闸门4：检测 Stage-1 本地模型输出末尾是否截断残缺。
    判定规则：
      1. 末尾3个结论标签（CONCLUDE_FAST/DEEP/ALL）任一缺失 → 截断
      2. 最后一个板块（REF_LIST）无参考文献行 → 截断
      3. 末尾句子以未闭合标点/半句话收尾 → 截断
    返回 (是否截断, 原因列表)
    """
    if not framework:
        return True, ["框架为空"]

    issues = []
    # 规则1：结论标签缺失
    for tag in ["【#CONCLUDE_FAST#】", "【#CONCLUDE_DEEP#】", "【#CONCLUDE_ALL#】",
                "【#REF_LIST#】"]:
        if tag not in framework:
            issues.append(f"缺少{tag}")

    # 规则2：REF_LIST 无有效参考文献行
    ref_match = re.search(r'【#REF_LIST#】([\s\S]*)$', framework)
    if ref_match:
        ref_body = ref_match.group(1).strip()
        if not re.search(r'\[(\d+)\]', ref_body):
            issues.append("REF_LIST无参考文献条目")
        # 若截断到 REF_LIST 中间（只有标题无内容）
        elif len(ref_body) < 10:
            issues.append("REF_LIST内容过短（疑似截断）")

    # 规则3：末尾句子不完整（以冒号/逗号/破折号/中文冒号收尾）
    tail = framework.strip()
    if tail and tail[-1] in "：:,，、;；—…":
        issues.append("末尾句子未闭合（疑似截断）")

    return len(issues) > 0, issues


def gate4_regenerate_framework(kb_cards, persona, topic, use_ollama, ollama_model, tracker,
                               max_retries=2):
    """闸门4：生成框架 + 截断检测 + 自动重生成（最多重试2次）"""
    attempt = 0
    while attempt <= max_retries:
        if attempt > 0:
            print(f"  ↻ 检测到截断，第{attempt}次重新生成...")
        framework = stage1_build_framework(kb_cards, persona, topic,
                                           use_ollama, ollama_model, tracker)
        if not framework:
            return None, "框架生成失败"
        truncated, reasons = gate4_check_truncation(framework)
        if not truncated:
            print(f"  ✓ Stage1完整性检测通过（第{attempt+1}次生成）")
            return framework, None
        print(f"  ⚠ Stage1截断检测：{reasons}")
        attempt += 1
    print(f"  ✗ Stage1连续{max_retries+1}次截断，使用最后一次结果并标记待补全")
    return framework, f"Stage1连续{max_retries+1}次截断"


# ======================== 闸门5：终稿引用自检 ========================
def gate5_reference_audit(article):
    """
    闸门5：终稿引用自检。
    1. 提取正文上角标引用编号 [n] 与内嵌引用 PMID:xxx（两种格式都识别）
    2. 校验一一对应：正文引用过的文献必须存在于参考文献；参考文献中未被正文引用的 = 无关文献，剔除
    3. 参考文献排序（优先级：国内官方指南 > 国际立场声明 > RCT > 综述/其他）
    返回 (修复后文章, 审计报告)
    """
    if not article:
        return article, {"status": "empty"}

    # ① 提取正文引用编号（排除 REF_LIST 区块内的 [n]）与内嵌PMID引用
    ref_section_start = article.find("【#REF_LIST#】")
    body = article[:ref_section_start] if ref_section_start != -1 else article
    ref_section = article[ref_section_start:] if ref_section_start != -1 else ""

    cited_in_body = set()
    for m in re.finditer(r'[\[［【]\s*(\d{1,3})\s*[\]］】]', body):
        cited_in_body.add(int(m.group(1)))

    # ①b 正文内嵌PMID引用（如：（Ganmaa et al., 2023, PMID:36441522））
    cited_pmids_in_body = set(re.findall(r'PMID[:_]?\s*(\d{6,9})', body))

    # ② 解析参考文献列表（含每条文献的PMID）
    ref_entries = []
    for m in re.finditer(r'^\[(\d+)\]\s*(.+)$', ref_section, re.MULTILINE):
        num = int(m.group(1))
        pmid_m = re.search(r'PMID[:_]?\s*(\d{6,9})', m.group(2))
        ref_entries.append({"num": num, "text": m.group(2).strip(),
                            "pmid": pmid_m.group(1) if pmid_m else None})

    ref_nums = {e["num"] for e in ref_entries}

    # ③ 判断文献是否被正文引用（编号角标 或 内嵌PMID 任一命中即视为已引用）
    #    官方权威指南（膳食指南/WHO等）属于权威来源声明，即使无角标引用也必须保留
    def is_official_guide_entry(e):
        return bool(re.search(r'膳食指南|膳食营养|Guideline|WHO|世界卫生组织|中国营养学会', e["text"]))
    def is_cited(e):
        if is_official_guide_entry(e):
            return True
        if e["num"] in cited_in_body:
            return True
        if e["pmid"] and e["pmid"] in cited_pmids_in_body:
            return True
        return False

    # ④ 剔除未被正文引用的无关文献（保留被引用的）
    kept_entries = [e for e in ref_entries if is_cited(e)]
    removed_entries = [e for e in ref_entries if not is_cited(e)]
    missing = sorted([n for n in cited_in_body if n not in ref_nums])

    # ⑤ 参考文献排序：指南 > 立场声明 > RCT > 综述
    def ref_priority(e):
        t = e["text"]
        if re.search(r'膳食指南|膳食营养|指南|Guideline|中国营养学会|WHO|世界卫生组织', t):
            return 0   # 国内官方指南 / 国际权威指南
        if re.search(r'立场声明|position paper|position statement|Position', t):
            return 1   # 国际立场声明
        if re.search(r'randomized|RCT|随机对照|trial|Trial', t):
            return 2   # RCT随机对照试验
        return 3       # 综述/其他

    kept_entries.sort(key=lambda e: (ref_priority(e), e["num"]))
    # 重新编号（保证正文角标与文末编号一致）
    renumbered = []
    mapping = {}
    for new_num, e in enumerate(kept_entries, start=1):
        mapping[e["num"]] = new_num
        renumbered.append({"num": new_num, "text": e["text"]})

    # ⑥ 重建正文角标（将旧编号映射为新编号）——仅替换正文部分
    def replace_cite(m):
        old = int(m.group(1))
        if old in mapping:
            return f"[{mapping[old]}]"
        return m.group(0)
    new_body = re.sub(r'[\[［【]\s*(\d{1,3})\s*[\]］】]', replace_cite, body)

    # ⑦ 重建参考文献区块
    new_ref = "【#REF_LIST#】\n" + "\n".join(f"[{e['num']}] {e['text']}" for e in renumbered) + "\n"
    repaired = new_body + "\n\n" + new_ref

    report = {
        "status": "ok",
        "cited_in_body": len(cited_in_body),
        "cited_pmids_in_body": len(cited_pmids_in_body),
        "ref_total": len(ref_entries),
        "uncited_removed": [f"[{e['num']}] {e['text'][:50]}" for e in removed_entries],
        "missing_citations": missing,
        "ref_final": len(renumbered),
    }
    return repaired, report


# ======================== 官方权威指南补充（闸门5延伸） ========================
OFFICIAL_GUIDES = [
    {"match": ["中国居民膳食指南", "膳食指南"], "ref": "中国营养学会. 中国居民膳食指南2022. 北京: 人民卫生出版社. 2022."},
    {"match": ["WHO", "世界卫生组织"], "ref": "World Health Organization (WHO). Healthy diet. 2020. https://www.who.int/news-room/fact-sheets/detail/healthy-diet"},
    {"match": ["中国学龄儿童膳食指南"], "ref": "中国营养学会. 中国学龄儿童膳食指南2022. 北京: 人民卫生出版社. 2022."},
]


def ensure_official_guides(article):
    """
    将母稿META区块声明的官方权威指南补充进参考文献（若缺失）。
    优先级：国内官方指南 > 国际权威指南（WHO等），追加到REF_LIST最前。
    返回 (补充后文章, 已补充指南列表)
    """
    if not article:
        return article, []
    # 解析 META 中"权威来源"声明
    meta_m = re.search(r'【#META#】([\s\S]*?)(?:【#ALL_INTRO#】|$)', article)
    declared = ""
    if meta_m:
        src_m = re.search(r'权威来源[:：]\s*(.+)', meta_m.group(1))
        if src_m:
            declared = src_m.group(1).strip()
    if not declared:
        return article, []

    # 当前REF_LIST已有的内容（判断是否已包含指南）
    ref_m = re.search(r'【#REF_LIST#】([\s\S]*)$', article)
    ref_body = ref_m.group(1) if ref_m else ""

    added = []
    for guide in OFFICIAL_GUIDES:
        # META 声明中包含该指南关键词 且 REF_LIST 中尚未出现
        if any(k in declared for k in guide["match"]) and \
           not any(k in ref_body for k in guide["match"]):
            added.append(guide["ref"])
            print(f"  ✓ 补充官方权威指南至参考文献：{guide['ref'][:40]}...")

    if not added:
        return article, []

    # 母稿缺少【#REF_LIST#】标签时无法定位插入点，跳过补充（避免 ref_m 为 None 崩溃）
    if ref_m is None:
        print("  ⚠ 母稿缺少【#REF_LIST#】标签，跳过官方指南补充")
        return article, []

    # 重建 REF_LIST：官方指南插到最前，原有文献编号整体顺延
    body_part = article[:ref_m.start()]
    ref_body_part = article[ref_m.start():]
    guide_lines = "\n".join(f"[{i+1}] {r}" for i, r in enumerate(added))
    # 原文献行重新编号（顺延 len(added)），避免与指南编号冲突
    offset = len(added)
    renumbered_lines = []
    for line in ref_body_part.split("\n"):
        line = line.rstrip()
        m = re.match(r'^\[(\d+)\]\s*(.*)$', line)
        if m:
            renumbered_lines.append(f"[{int(m.group(1)) + offset}] {m.group(2)}")
        else:
            renumbered_lines.append(line)
    new_ref = "【#REF_LIST#】\n" + guide_lines + "\n" + "\n".join(renumbered_lines).lstrip("\n")
    # 正文角标同步偏移（+len(added)），保证 [n] 仍指向正确的文献
    shift = offset

    def shift_cite(m):
        return f"[{int(m.group(1)) + shift}]"

    new_body = re.sub(r'\[(\d{1,3})\]', shift_cite, body_part)
    return new_body + "\n" + new_ref, added


# ======================== 提示词模板 ========================
SYSTEM_STAGE1 = """你是营养学科普文章写作专家，为健康助手撰写科普文章母稿。所有输出必须遵守以下规则：
1. 严格固定文章板块标签，板块顺序不可调换、标签字符不允许修改、删减或者新增；
2. 【#标记名#】必须独占完整一行，必须使用【】符号包裹，该行不能附带空格、文字、符号；
3. 仅基于提供的本地知识库素材生成完整正文，不引入外网文献、不编造PMID编号；
4. 必须生成完整正文内容，每个板块都要有实质内容，禁止只写提纲或一句话带过；
5. 三层内容禁止同质化：速读卡纯实操、深度文讲原理、综述文做学术；
6. 禁止使用[待扩展]等占位标记，内容不够的部分用知识库已有信息充分展开；
7. 禁止使用绝对化表述（一定、根治、百分百、特效）；
8. 涉及疾病膳食建议需标注：建议咨询医生或营养师；
9. 参考文献只列知识库中真实存在的资料，格式：[序号] 机构/作者. 文献名称. 出版物. 年份。"""

SYSTEM_STAGE2 = """你是营养学文献检索专家，仅负责补充外文文献素材。所有输出必须遵守以下规则：
1. 保持母稿标签结构；初稿或写作计划不是事实来源，未获证据支持的内容必须删除或更正，只在现有板块内补充外文文献数据；
2. 所有【#标记名#】必须保持原样，独占完整一行；
3. 只能使用下方提供的联网检索文献，严禁编造任何PMID编号、虚构论文标题或期刊名称；
4. 参考文献列表中只能出现下方提供的联网文献，禁止自行添加任何不在素材列表中的文献；
5. 如果素材列表中没有的文献，绝对不能在正文中引用或出现在参考文献中；
6. 外文文献的随机对照试验、机构立场声明、流行病学数据放入综述层级与进阶拓展板块；
7. 生活化实操建议保留在基础正文和速读板块，不添加外文试验细节到速读卡；
8. 外网研究与本地知识库冲突时，对照研究设计、适用人群和证据局限；不能只按年份判断可信度，冲突放入学术争议板块；
9. 参考文献格式：[序号] 作者. 文献名称. 期刊. 年份. PMID:编号；
10. 三层摘要、三层结语必须拉开难度差距，浅层偏向实操，深层偏向学术循证；
11. 图表：只保留经本次证据核对的 chart 图表；按共享图表规则决定是否出图，允许0张。不得仅因初稿已有图就认定来源有效；共识基础内容区不得放图。"""

SYSTEM_STAGE3 = """你是格式校验专家。检查文章的母稿格式是否合规。"""


def build_mother_format(persona, topic, length_profile='standard'):
    policy = length_policy(length_profile)
    return f"""板块清单（顺序不可调换）：
【总则】下方"板块清单"中的板块定位文字（如"通用引言""共识基础内容""深度拓展""学术争议"等）仅用于说明各【#标记#】之间应写什么内容；正文中仅"深度拓展""学术争议""综述结论"可作为独立标题行（不编号），其余定位文字（尤其"通用引言""共识基础内容"）严禁原样写入正文。
【#META#】
标题：{topic}
人群标签：{persona}
分类：按本次主题选择一个实际分类名称，不得照抄分类候选列表
阅读时长_速读：约1分钟
阅读时长_深度：约3分钟
阅读时长_综述：约5分钟
权威来源：仅列本次提供且实际使用的来源；材料未提供时写“来源不足，待补充”，不得预填机构或指南名称

【字数弹性规则】各板块字数以参考值为准，内容表达完整优先；{policy['instruction']}。

{build_prompt_rules()}

【#ALL_INTRO#】通用引言（2~3句话）：点明{persona}人群核心痛点；仅在检索证据明确提供数据时引用统计数字，否则不写比例或人数，禁止编造调查

【#SUMMARY_FAST#】速读卡摘要：20-60字（参考约40字），纯实操行动建议（零基础用户）

【#SUMMARY_DEEP#】深度文摘要：40-90字（参考约60字），核心饮食调理方向（进阶读者）

【#SUMMARY_ALL#】综述摘要：50-120字（参考约80字），包含学界共识与现存分歧（专业读者）

【#COMMON_BEGIN#】共识基础内容（{policy['common']}）：底层原理、有证据的需求量、食物来源与行动清单，缺证据不补数字
一级标题：一、二、三；二级标题：（一）（二）（三）
【#COMMON_END#】

【#DEEP_PLUS_BEGIN#】深度拓展（{policy['deep']}）：细分场景、操作示例、适用范围与不能外推的特殊人群
格式（务必遵守，防止编号冲突）：板块标题单独一行写"深度拓展"（不编号）；其下仅用二级标题"（一）特殊人群"、"（二）细分场景深度拓展"；细分人群/场景条目用加粗短句或直接段落（禁止再用"一、""二、"一级编号，避免与前面共识板块编号重复）
【#DEEP_PLUS_END#】

【#DEBATE_ZONE_BEGIN#】学术争议（{policy['debate']}）：证据局限和未解决问题，不为凑争议虚构相反观点
【#DEBATE_ZONE_END#】

【#CONCLUDE_FAST#】速读卡结论：1~2句简洁行动纲领

【#CONCLUDE_DEEP#】深度文结论：内容总结+核心膳食建议

【#CONCLUDE_ALL#】综述结论：循证共识总结+研究局限与未来方向

【#REF_LIST#】仅列本次提供且正文实际使用的参考文献，不设最低条数，不为凑数补来源：[序号] 作者. 文献名称. 出版物. 年份"""


# ======================== Stage 1: 本地搭框架 ========================
def stage1_build_framework(kb_cards, persona, topic, use_ollama, ollama_model, tracker):
    """Stage 1: 本地大模型搭建框架"""
    print("\n--- Stage 1: 搭建框架 ---")
    mode = "Ollama本地" if use_ollama else "云端降级"
    print(f"  模式：{mode}")
    
    # 构建素材文本（num_ctx=4096自适应）：
    #   细分人群卡片全部进入素材（保证文章细分章节素材全覆盖）
    #   再补充通用主体卡片（前4张，支撑文章主体内容）
    #   素材总量控制在14张以内，适配4096上下文
    sub_cards = [c for c in kb_cards if c.get("sub_group")]
    gen_cards = [c for c in kb_cards if not c.get("sub_group")]
    top_cards = (sub_cards + gen_cards[:4])[:14]
    materials = "【本地知识库素材（每张卡片均备注来源与细分人群，仅做参考，不写入正文）】\n"
    for i, c in enumerate(top_cards):
        source_note = ""
        if c.get("sub_group"):
            source_note += f" | 细分人群：{c['sub_group']}"
        if c.get("source_channel"):
            source_note += f" | 来源渠道：{c['source_channel']}"
        if c.get("orig_title"):
            source_note += f" | 原文：{c['orig_title'][:40]}"
        if c.get("ingest_time"):
            source_note += f" | 入库：{c['ingest_time'][:10]}"
        content_len = 120 if c.get("sub_group") else 150
        materials += f"\n[{i+1}] {c.get('title','')}{source_note}\n内容：{c.get('content','')[:content_len]}\n"
    
    prompt = f"""请根据以下本地知识库素材，为「{topic}」生成一篇完整的科普文章正文。
目标人群：{persona}。
文章定位：以{persona}整体为写作对象，主题覆盖全人群通用要点；细分人群（如素材中标注"细分人群"的卡片）不作为独立文章主题，而是在文章【#DEEP_PLUS_BEGIN#】板块的特殊人群章节内按细分人群逐一展开。
{persona}常见细分人群（仅展开素材中实际出现的细分人群，禁止凭空杜撰与{persona}无关的人群）：严格按上方知识库素材中标注"细分人群"的卡片逐一展开。

{materials}

【生成要求】
1. 仅基于上述知识库素材生成完整正文，不引入外部文献
2. 所有标签齐全、板块顺序正确
3. 三层难度递进：速读卡(纯实操)→深度文(原理+清单)→综述文(学术循证)
4. 每个板块必须有实质内容，禁止只写提纲，禁止使用[待扩展]占位标记
5. 深度拓展板块的特殊人群章节：按细分人群逐一展开（如"体育特长生需额外补充…"、"素食者需注意…"、"乳糖不耐受者可采用…"），每个细分人群给出针对性建议
6. 学术争议板块要列出知识库中存在的分歧观点
7. 参考文献只列知识库中真实存在的资料
8. 涉及细化知识点（如菠菜草酸焯水、负重运动清单、尿钙流失机制等）要充分展开
9. 图表：遵循文末【图表规则】，不设最低图数，允许0张；材料不足用文字或证据表，比例也必须有分母和原始数据依据。Stage1未提供食物数据库数据集，禁止制作每100克食物成分图。

{build_mother_format(persona, topic)}"""
    
    if use_ollama:
        framework = call_ollama(prompt, SYSTEM_STAGE1, ollama_model, tracker,
                               "Stage1框架", temp=0.3, max_tokens=2500)
    else:
        framework = call_cloud(prompt, SYSTEM_STAGE1, tracker,
                              "Stage1框架", temp=0.5, max_tokens=3000)
    
    if framework:
        print(f"  ✓ 框架完成：{len(framework)}字")
    return framework


def stage1_build_plan(kb_cards, web_materials, ledger, persona, topic, use_ollama, ollama_model, tracker):
    seed,catalog=build_plan_seed(kb_cards,web_materials,ledger,topic,persona)
    if not use_ollama:
        return seed, {'origin':'deterministic_fallback','errors':['local_model_unavailable'],'model_plan_accepted':False}
    prompt=("只输出JSON写作计划，不写文章、不补充事实。保持schema_version、topic、audience、scope_text、missing_evidence和sections顺序原样；"
            "每节仅改questions为本次材料支持的问题，并从允许的source_ids/claim_ids中选择，不得创造ID。"
            "计划不是证据，不能加入没有来源的剂量结论。\n计划模板："+json.dumps(seed,ensure_ascii=False)
            +"\n本次证据目录："+json.dumps(catalog,ensure_ascii=False))
    raw=call_ollama(prompt,'你是写作计划整理员，只输出一个JSON对象。',ollama_model,tracker,'Stage1证据计划',temp=0.1,max_tokens=1800)
    return parse_plan(raw,seed)


# ======================== Stage 2: 云端外扩 ========================
def stage2_expand(framework, web_materials, persona, topic, tracker, correction_feedback="", food_dataset=None, claim_ledger=None, article_plan=None, local_materials=None, length_profile='standard', citation_slots=None):
    """Stage 2: 云端API外扩补强"""
    print("\n--- Stage 2: 云端外扩 ---")
    policy = length_policy(length_profile)
    if any(literature_content_issue(item) for item in web_materials):
        raise ValueError("literature_evidence_contains_metadata_only_or_insufficient_content")
    
    # 构建联网素材文本 + 明确列出可用文献清单（防止云端编造）
    # 有 PMID 用 PMID 标注；无 PMID（如 Crossref 仅 DOI）用 DOI 标注，禁止模型为其编造 PMID
    claim_ledger = claim_ledger if claim_ledger is not None else build_claim_ledger(web_materials, topic, persona)
    prompt_pack = build_evidence_pack(web_materials)
    slots = citation_slots if citation_slots is not None else build_citation_slots(
        web_materials, local_materials or [])
    pack_by_ref = {_web_ref_id(record): record for record in prompt_pack["records"]}
    web_text = "【可用来源清单（联网与本地使用同一编号序列，正文角标只能用这些编号）】\n"
    for slot in slots:
        if slot["kind"] != "web":
            continue
        m = pack_by_ref.get(slot["ref_id"], slot["record"])
        content_text = m.get("prompt_excerpt") or str(m.get("content") or "")[:1200]
        report = m.get("excerpt_report")
        web_text += (f"\n[{slot['n']}] {slot['ref_id']}\n标题：{m.get('title','')}\n"
                     f"作者：{m.get('authors','')}\n期刊：{m.get('journal','')}\n年份：{m.get('pubdate','')}\n内容：{content_text}\n")
        if report:
            web_text += f"选文报告（不是医学审核）：{json.dumps(report, ensure_ascii=False)}\n"
    for slot in slots:
        if slot["kind"] != "local":
            continue
        card = slot["record"]
        web_text += (f"\n[{slot['n']}] {slot['ref_id']}（本地官方来源）\n"
                     f"标题：{card.get('title','')}\n文件：{card.get('source_file','')}\n"
                     f"页码：第{card.get('page','')}页\n定位：{card.get('locator','')}\n"
                     f"内容：{str(card.get('content') or '')[:1200]}\n")

    # 明确列出允许引用的PMID白名单（无PMID的文献仅以DOI标注，不允许为其编造PMID）
    allowed_pmids = [m.get("pmid", "") for m in web_materials if m.get("pmid")]
    allowed_pmids_str = ", ".join([f"PMID:{p}" for p in allowed_pmids]) if allowed_pmids else "（无，仅可引用上方以 DOI 或 URL 标注的来源）"
    # 编号契约：联网 + 本地来源共用一套编号，正文角标只能落在清单范围内。
    cite_total = len(slots)
    cite_range_str = f"[1]–[{cite_total}]" if cite_total else "（本次无可用来源，正文不得使用 [数字] 角标）"
    local_total = sum(1 for slot in slots if slot["kind"] == "local")
    local_contract = (
        f"\n本次清单含 {local_total} 条本地官方来源（带文件名与页码）。引用本地片段的论断必须写 [n]，"
        "且 n 指向该片段所在编号；文末参考文献由系统按清单回填为「[n] 机构/作者. 标题. 年份. 本地文件: 文件名 第X页. LOCATOR:… [LOCAL:…]」，"
        "正文不要自行编造文件名或页码。"
        if local_total else "\n本次没有可引用的本地来源：不得使用本地文件名/页码作为引用。")
    
    prompt = f"""以下是一篇关于「{topic}」的科普文章初稿（基于本地知识库生成）。
请仅使用下方清单中的真实来源（联网文献与本地官方来源）补充与校正文章。

【文章初稿】
{framework}

{web_text}

【允许引用的PMID白名单（只能使用以下PMID，禁止添加任何其他PMID）】
{allowed_pmids_str}

【补强要求】
1. 保持母稿标签结构；初稿或写作计划不是事实来源，未获证据支持的内容必须删除或更正
2. 所有【#标记名#】必须保持原样，独占完整一行
3. 必须确保输出包含全部15个母稿标签：【#META#】【#ALL_INTRO#】【#SUMMARY_FAST#】【#SUMMARY_DEEP#】【#SUMMARY_ALL#】【#COMMON_BEGIN#】【#COMMON_END#】【#DEEP_PLUS_BEGIN#】【#DEEP_PLUS_END#】【#DEBATE_ZONE_BEGIN#】【#DEBATE_ZONE_END#】【#CONCLUDE_FAST#】【#CONCLUDE_DEEP#】【#CONCLUDE_ALL#】【#REF_LIST#】
4. 如果初稿中缺失某些标签（可能被截断），必须补全这些标签及其内容
5. 只能使用上方白名单中的PMID；无PMID的来源以本次实际提供的DOI或URL标注，禁止为官网资料编造PMID、DOI或发布日期
6. 参考文献列表中只能出现上方清单中的来源（联网与本地），禁止自行添加任何其他文献
7. 将联网文献的试验数据、权威声明放入综述层级和进阶拓展板块
8. 生活化实操建议保留在基础正文和速读板块，不添加外文试验到速读卡
9. 重复结论合并精简，观点冲突放入争议板块
10. 引用格式硬性要求：正文内引用统一使用[序号]上角标（如"研究显示……[1]"），严禁在正文内使用（作者, 年份, PMID:xxx）内嵌格式；文末参考文献列表必须以[序号]开头，格式：[序号] 作者. 文献名称. 期刊. 年份. PMID:编号（本地来源条目由系统回填文件名与页码）
11. 字数要求：{policy['instruction']}
12. 图表：逐一用本次材料核对初稿图表的来源、数值、人群、单位与口径；无依据的删除，有依据的保留。允许0张，不为凑数补图；共识基础内容区不得出现图表。推荐范围、模型转折点和置信区间不得当成同一统计量画比较图。
13. 编号规范：共识基础内容板块用一级编号（一、二、三）；深度拓展板块与学术争议板块内只用二级编号（一）（二）与加粗短句，禁止使用一级编号，避免与共识板块编号重复（初稿若违反，外扩时改正）
14. 输出完整的补强后文章（包含所有母稿标记）
15. 逐项核对三层摘要、行动清单与三层结论的总量/额外补充、时机、人群和补充剂必要性，不得前后矛盾；所有派生档位均须保留关键适用边界。研究结局、推荐范围与个体阈值不可混同。
16. 每段聚焦明确问题，引用紧跟所支持的句子；关键适用范围和排除条件必须写入通用引言或共识正文，不能只写在摘要或综述。公开正文不输出内部claim_id或审核JSON。
17. 引用编号契约：正文角标只能使用 {cite_range_str}，编号与上方来源清单一一对应（联网与本地同一序列）；本地来源被引用时也必须写 [n]，禁止只写文件名或页码；禁止引用超范围编号；编号只能挂在被该片段直接支持的句子上，绝不能用编号凑引用。{local_contract}
{sentence_slot_rules()}

{build_prompt_rules()}"""
    
    if article_plan is not None:
        # 本地来源已在上方清单中按同一编号列出，这里不再重复贴 JSON 片段。
        prompt += "\n【本地来源使用边界】本地编号只能按上方所列片段内容引用；片段未覆盖的结论不得借该编号背书。\n"
        prompt = prompt.replace("【文章初稿】", "【结构化写作计划（不是初稿或证据）】")
        prompt += "\n按计划组织内容，基于本次来源一次写出完整母稿；不得复制计划JSON到正文。\n" + build_mother_format(persona, topic, length_profile)

    if claim_ledger.get("configured"):
        prompt += "\n【核心论断边界（不是审核通过证明）】\n" + prompt_claim_constraints(claim_ledger)

    if food_dataset:
        prompt += ("\n【食物数据库数据集】\n" + json.dumps(food_dataset, ensure_ascii=False)
                   + "\n每100克食物比较图仅用 type: bar，必须写 dataset_id（原样）、nutrient（营养字段名）、food_ids（与数据行依次对应的逗号分隔ID）。"
                     "图中名称和数值须与记录一致，缺失值不能画成零。该数据集不代表原始医学来源已经核验。")
    else:
        prompt += "\n本次未提供食物数据库数据集：禁止制作每100克定量食物图，不得从记忆编写食物成分表数值。"
    if correction_feedback:
        prompt += ("\n\n【旧稿审阅意见（仅用于纠错，不作为事实来源）】\n"
                   + str(correction_feedback)[:3000]
                   + "\n保留主题与目标人群，纠正上述问题；不得把审阅意见当作引用依据。")
    prompt += "\n【证据边界】初稿不是证据。初稿中的调查比例、患病率等数字，若提供的检索材料未支持，必须删除。图表只采用有可核验出处的数字；不得为凑图表数量编造数值、来源或口径。"
    prompt += "\n【医学解释与引证边界】\n" + interpretation_guardrails(topic)
    prompt += ("\n【分层摘要与结论契约】短摘要也必须保留对应引用；不放试验细节不等于删除来源。"
               "每句保留的数值或医学建议不能删除适用人群和条件；字数不足时宁可减少建议数量。"
               "三层摘要、行动清单和结语逐项对照正文及来源，删除一条建议可以，扩大其适用范围不可以。"
               "引用紧随被支持的句子，不自动继承相邻句的引证；没有对应证据则删除该论断或明确证据不足。")
    expanded = call_cloud(prompt, SYSTEM_STAGE2, tracker,
                         "Stage2外扩", temp=0.7, max_tokens=policy['max_tokens'])
    
    if expanded:
        print(f"  ✓ 外扩完成：{len(expanded)}字")
    return expanded


# ======================== Stage 3: 格式校验 ========================
_CN_DIGITS = "零一二三四五六七八九"


def _cn_number(value):
    """1 → 一、10 → 十、12 → 十二（章节编号只用到两位数）"""
    if value <= 0:
        return str(value)
    if value < 10:
        return _CN_DIGITS[value]
    if value == 10:
        return "十"
    if value < 20:
        return "十" + _CN_DIGITS[value % 10]
    tens, ones = divmod(value, 10)
    return _CN_DIGITS[tens] + "十" + ("" if ones == 0 else _CN_DIGITS[ones])


def _cn_to_int(text):
    """把「一」「十」「十二」「二十一」还原成整数；认不出返回 0"""
    if not text:
        return 0
    if text == "十":
        return 10
    if "十" in text:
        tens, _, ones = text.partition("十")
        tens_value = 10 if not tens else (_CN_DIGITS.index(tens) if tens in _CN_DIGITS else 0) * 10
        return tens_value + (_CN_DIGITS.index(ones) if ones in _CN_DIGITS else 0)
    return _CN_DIGITS.index(text) if text in _CN_DIGITS else 0


def renumber_debate_headings(article):
    """学术争议板块内的一级编号改成二级编号（只改编号字符，不动标题文字）。

    归因（docs/193 §5.2）：实测样本在共识区与争议区都用「一、二、三」，
    触发"全篇一级编号重复"。旧提示词只约束了深度拓展板块，没提争议板块，
    模型按"章节"习惯写了一级编号；后处理也没有重编号这一步。

    修在确定性后处理层：提示词可能继续漏，重编号是每次生成都会执行的。
    只处理【#DEBATE_ZONE_BEGIN#】…【#DEBATE_ZONE_END#】区间，避开共识区与
    正文里的"一、""二、"列表；已有（一）（二）时从最大编号续写，不造重号。
    返回 (正文, 记录)。记录进 result，便于审计改了什么。
    """
    report = {"renumbered": 0, "items": []}
    begin, end = "【#DEBATE_ZONE_BEGIN#】", "【#DEBATE_ZONE_END#】"
    i, j = article.find(begin), article.find(end)
    if i == -1 or j == -1 or j <= i:
        return article, report
    zone = article[i + len(begin):j]

    existing = re.findall(r"^（([一二三四五六七八九十百]+)）", zone, re.M)
    start = max([_cn_to_int(item) for item in existing] or [0]) + 1

    counter = {"value": start}

    def _replace(match):
        target = _cn_number(counter["value"])
        counter["value"] += 1
        report["renumbered"] += 1
        report["items"].append({"from": match.group(0), "to": f"（{target}）"})
        return f"（{target}）"

    renumbered = re.sub(r"^([一二三四五六七八九十百]+)、(?=\S)", _replace, zone, flags=re.M)
    if not report["renumbered"]:
        return article, report
    return article[:i + len(begin)] + renumbered + article[j:], report


def _structure_check(article):
    """结构校验：模板标记残留 + 一级编号重复 + DEEP_PLUS 板块编号冲突
    防止出现历史问题：『通用引言/共识基础内容』残留正文、『特殊人群』用一、二、一级编号与前面板块冲突"""
    errors = []

    # 1. 模板标记残留：这些是模板内部描述文字，严禁出现在正文标题
    for label in ["通用引言", "共识基础内容"]:
        for line in article.split('\n'):
            if line.strip() == label:
                errors.append(f"正文包含模板标记残留『{label}』（该行应删除，禁止写入正文标题）")

    # 2. 提取 DEEP_PLUS 板块
    m = re.search(r"【#DEEP_PLUS_BEGIN#】(.*?)【#DEEP_PLUS_END#】", article, re.S)
    dp = m.group(1) if m else ""

    # 3. DEEP_PLUS 板块内禁止使用"一、""二、"一级编号（应使用（一）（二）二级编号或直接段落）
    if dp:
        h1_in_dp = re.findall(r"^[一二三四五六七八九十百]+、", dp, re.M)
        if h1_in_dp:
            errors.append(f"DEEP_PLUS 板块内使用了{len(h1_in_dp)}个一级编号{h1_in_dp[:4]}，应改用二级编号（一）（二），避免与前面共识板块编号冲突")

    # 4. 全篇一级编号重复检测
    all_h1 = re.findall(r"^([一二三四五六七八九十百]+)、", article, re.M)
    if len(all_h1) != len(set(all_h1)):
        errors.append(f"全篇一级编号重复: {all_h1}")

    # 5. 深度拓展板块：若存在裸标题（特殊人群/细分场景/深度拓展），应能匹配板块标题规范
    for lbl in ["深度拓展", "特殊人群", "细分场景"]:
        if dp and lbl not in dp:
            pass  # 板块内部结构灵活，不强校验标题必须存在

    return errors


def stage3_validate(article, use_ollama, ollama_model, tracker):
    """Stage 3: 格式校验"""
    print("\n--- Stage 3: 格式校验 ---")
    print("  模式：确定性规则（不调用模型）")
    
    required_tags = MOTHER_TAGS
    
    # 简单检查标签完整性
    missing = [tag for tag in required_tags if tag not in article]
    order_ok = all(article.find(required_tags[i]) < article.find(required_tags[i+1])
                   for i in range(len(required_tags)-1) if required_tags[i] in article and required_tags[i+1] in article)

    # 结构校验（模板残留 / 编号冲突 / 图表板块归属）
    structure_errors = _structure_check(article)
    structure_errors.extend(check_placement(article))
    if structure_errors:
        for e in structure_errors:
            print(f"  ⚠ {e}")

    # 图表校验：解析不了的 chart 块在前端会退化成一段裸露的反引号文本，
    # 所以这里必须在交付前拦住，而不是等人打开页面才发现
    chart_report = lint_text(article)
    for e in chart_report.errors:
        print(f"  ⚠ {e}")
    for w in chart_report.warnings:
        print(f"  - {w}")
    print(f"  {chart_report.summary()}")

    if not missing and order_ok and not structure_errors and not chart_report.errors:
        print(f"  ✓ 格式校验通过（15个标签齐全，顺序正确，结构合规，图表可渲染）")
        return {
            "pass": True, "missing": [], "order_ok": True, "structure_errors": [],
            "chart_total": chart_report.total, "chart_errors": [], "chart_warnings": chart_report.warnings,
        }
    
    print(f"  ⚠ 格式问题：缺失{len(missing)}个标签，顺序{'正确' if order_ok else '错误'}"
          + (f"，结构问题{len(structure_errors)}处" if structure_errors else "")
          + (f"，图表问题{len(chart_report.errors)}处" if chart_report.errors else ""))
    if missing:
        print(f"    缺失：{missing}")
    
    return {
        "pass": False, "missing": missing, "order_ok": order_ok, "structure_errors": structure_errors,
        "chart_total": chart_report.total, "chart_errors": chart_report.errors,
        "chart_warnings": chart_report.warnings,
    }


# ======================== 主流程 ========================
@checkpointed
def run_pipeline(group, persona, topic, pubmed_keywords, correction_feedback="", food_dataset=None, planning=True,
                 *, evidence_pack=None):
    """运行完整双模型流水线。

    ``evidence_pack`` 为受控固定证据包入口（默认 ``None``，旧调用行为不变）。
    传入时跳过知识库检索、联网检索与核心证据补全，只使用包内冻结的证据、
    引用槽与图表版本；包不合法、证据撤回/篡改/图表漂移一律抛错阻断。
    """
    print("=" * 70)
    print("v3.2 双模型流水线 — 母稿生成")
    print("=" * 70)

    # 写作前人群门禁（docs/310 阶段 A）：题目指向的人 vs 声明人群 vs persona。
    # 放在最前面是有意的 —— 冲突/不清必须在**任何检索与模型调用之前**停下，
    # 否则会先花掉检索配额、留下半成品任务，再报一个下游看不懂的错。
    from services.article_audience_scope import check_before_writing
    _audience = check_before_writing(
        group, topic, persona=persona, stage="pipeline_entry",
    )
    if _audience.matched_terms:
        print(f"[人群门禁] {_audience.decision}：命中 {_audience.matched_terms}")

    print(f"人群：{group}")
    print(f"主题：{topic}")
    print(f"时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    
    # Stage 0: 知识库检索
    print("\n--- Stage 0: 知识库检索 ---")
    fixed_mode = evidence_pack is not None
    fixed_evidence_report = {"applied": False}
    if fixed_mode:
        # 固定证据模式：检索、闸门2/3、核心补全全部不执行，直接读取冻结证据。
        # 这是受控入口，不是放宽：证据不足、撤回、篡改或图表版本漂移都会抛错。
        from agent.team.roles.content.adapters.fixed_evidence import (
            CAPABILITY_BOUNDARY, FixedEvidenceError, pack_records, record_digest, restore_slots,
            unpack_records, validate_pack, verify_chart_digest,
        )

        fixed_pack = validate_pack(evidence_pack, expected_topic=topic, expected_group=group)
        kb_cards, web_materials = unpack_records(fixed_pack)
        if any(
            not web_excerpt_applies_to(card, group)
            or (persona and not web_excerpt_applies_to(card, persona))
            for card in kb_cards
        ):
            raise FixedEvidenceError(
                "fixed_evidence_web_population_out_of_scope",
                "固定证据包中的网页摘录未经当前文章人群授权",
            )
        # Fixed records store the canonical ID at the card root, unlike retrieval hits.
        scenario_hits = []
        for card in kb_cards:
            metadata = dict(card.get("metadata") or {})
            document_id = (card.get("document_id") or metadata.get("document_id")
                           or metadata.get("_document_id") or card.get("_id")
                           or metadata.get("id") or card.get("card_id"))
            if document_id:
                metadata["document_id"] = document_id
            scenario_hits.append({**card, "metadata": metadata})
        applicable, scenario_gate = _article_scenario_gate(scenario_hits, topic, group)
        if (scenario_gate.get("gate_applied") and len(applicable) == len(scenario_hits)
                and persona and persona != group):
            # Persona also reaches the writing prompt and can narrow the audience.
            applicable, scenario_gate = _article_scenario_gate(scenario_hits, topic, persona)
        if len(applicable) != len(scenario_hits):
            # A frozen pack is atomic. Dropping items would invalidate its citation slots.
            error = FixedEvidenceError(
                "fixed_evidence_scenario_blocked",
                f"固定证据包的试点证据不适用于本次写作：{scenario_gate.get('code')}",
            )
            error.retrieval_report = {"mode": "fixed_evidence", "scenario_gate": scenario_gate}
            raise error

        citation_slots = restore_slots(fixed_pack, kb_cards, web_materials)
        print(f"  固定证据包：{fixed_pack['pack_id']}"
              f"（版本 {fixed_pack['evidence_version'][:16]}…，状态 {fixed_pack.get('status')}）")
        print("  固定证据模式：跳过检索/补全，禁止内部重新检索替换材料")

        retrieval_report = {
            "local": {"status": "fixed_evidence"},
            "web": [],
            "mode": "fixed_evidence",
            "pack_id": fixed_pack["pack_id"],
            "evidence_version": fixed_pack["evidence_version"],
            "retrieval_disabled": True,
            "scenario_gate": scenario_gate,
        }
        gate3_report = {"original": len(kb_cards), "after_dedup": len(kb_cards),
                        "after_screen": len(kb_cards), "dropped": [],
                        "mode": "fixed_evidence"}
        local_topic_report = {"profile": "fixed_evidence", "configured": False,
                              "input": len(kb_cards), "kept": len(kb_cards),
                              "dropped": [], "clinical_review_complete": False}
        gate2_report = []
        invalid_literature = []
        literature_sources = sorted({str(item.get("source") or "")
                                     for item in fixed_pack["items"] if item.get("source")})
        verified_pmids = {str(item["record"].get("pmid"))
                          for item in fixed_pack["items"]
                          if item.get("kind") == "web" and item["record"].get("pmid")}
        local_slot_cards = [slot["record"] for slot in citation_slots if slot["kind"] == "local"]
        retrieval_report["citation_slots"] = {
            "total": len(citation_slots),
            "web": len(citation_slots) - len(local_slot_cards),
            "local": len(local_slot_cards),
            "local_with_locator": sum(1 for card in local_slot_cards if card.get("locator")),
            "local_without_locator_excluded": 0,
            "mode": "fixed_evidence",
            "items": [{"n": slot["n"], "kind": slot["kind"], "ref_id": slot["ref_id"],
                       "page": slot["record"].get("page", ""),
                       "source_file": slot["record"].get("source_file", "")}
                      for slot in citation_slots],
        }
        print(f"  冻结引用编号池：{len(citation_slots)}个（本地 {len(local_slot_cards)} 个）")
        claim_ledger = build_claim_ledger(kb_cards + web_materials, topic, persona)
        chart_digest_value = verify_chart_digest(fixed_pack, claim_ledger)
        # 只为报告计算摘要预算；不替换冻结材料。
        abstract_pack = build_evidence_pack(web_materials)
        fixed_evidence_report = {
            "applied": True,
            "mode": "fixed_evidence",
            "pack_id": fixed_pack["pack_id"],
            "evidence_version": fixed_pack["evidence_version"],
            "records_sha256": record_digest(
                sorted(pack_records(fixed_pack), key=record_digest)),
            "chart_digest": chart_digest_value,
            "status": fixed_pack.get("status"),
            "retrieval_disabled": True,
            "evidence_ids": [item["evidence_id"] for item in fixed_pack["items"]],
            "slot_count": len(citation_slots),
            "local_citation_slots": len(local_slot_cards),
            "local_without_locator_excluded": 0,
            "gaps": fixed_pack.get("gaps") or [],
            "excluded_sources": fixed_pack.get("excluded_sources") or [],
            "capability_boundary": CAPABILITY_BOUNDARY,
        }
        retrieval_report["degraded"] = False
        evidence_gate_report = {
            "usable_local_cards": len(kb_cards),
            "usable_web_materials": len(web_materials),
            "rejected_web_materials": 0,
            "medical_review_complete": False,
            "mode": "fixed_evidence",
        }
    else:
        retrieval_report = {"local":{"status":"not_reported"},"web":[]}
        kb_cards_raw = retrieve_from_kb(topic, group, top_n=14, diagnostics=retrieval_report["local"])
        if persona and persona != group:
            kb_cards_raw = [card for card in kb_cards_raw if web_excerpt_applies_to(card, persona)]
        print(f"  检索到{len(kb_cards_raw)}张卡片")
        for i, c in enumerate(kb_cards_raw[:5]):
            print(f"    [{i+1}] {c.get('title','')[:50]} (相似度:{c.get('similarity',0):.3f})")

        # 闸门3：本地知识库预处理（批量去重 + 内容筛查 + 无关卡片剔除）
        print("\n--- 闸门3: 知识库预处理 ---")
        kb_cards, gate3_report = gate3_kb_preprocess(kb_cards_raw, group)
        print(f"  去重前{gate3_report['original']}张 → 去重后{gate3_report['after_dedup']}张 → 筛查后{gate3_report['after_screen']}张")
        if gate3_report["dropped"]:
            print(f"  剔除无关卡片{len(gate3_report['dropped'])}张：{gate3_report['dropped'][:3]}")

        kb_cards, local_topic_report = filter_for_article(kb_cards, topic, group)

        # Stage 0.5: 联网搜索（多源回退：PubMed → Europe-PMC → Semantic Scholar → Crossref）
        print("\n--- Stage 0.5: 联网搜索（多源回退） ---")
        pubmed_keywords, used_default_kw = resolve_pubmed_keywords(group, pubmed_keywords)
        if used_default_kw:
            print(f"  未提供检索关键词，按人群[{group}]使用默认映射：{pubmed_keywords}")
        existing_ids = {c.get("card_id", "") for c in kb_cards}
        web_materials = []
        verified_pmids = set()  # 记录所有真实获取的PMID（白名单，用于幻觉检测）
        literature_sources = []  # 记录命中的文献来源
        for kw in pubmed_keywords:
            print(f"  [检索] {kw}")
            search_report = {"status":"not_reported"}
            results, used_source = search_literature_online(kw, max_results=3, exclude_ids=existing_ids, diagnostics=search_report)
            retrieval_report["web"].append(search_report)
            if used_source and used_source not in literature_sources:
                literature_sources.append(used_source)
            for r in results:
                pmid_num = r.get("pmid", "")
                if pmid_num:
                    verified_pmids.add(pmid_num)
            web_materials.extend(results)
            time.sleep(1)
        if not pubmed_keywords:
            lit_summary = "未执行检索（无关键词）"
        elif literature_sources:
            lit_summary = f"来源：{literature_sources}"
        else:
            states = [report.get("status") for report in retrieval_report["web"]]
            lit_summary = "所有已尝试来源请求失败" if states and all(state=="unavailable" for state in states) else "没有可用正文材料（题录不足或无命中），详见检索报告"
        print(f"  联网新文献：{len(web_materials)}篇（{lit_summary}）")

        # 闸门2：主题相关性强制过滤（人群+关键词+主题黑名单）
        print("\n--- 闸门2: 文献主题相关性过滤 ---")
        web_materials, gate2_report = gate2_topic_filter(web_materials, group, topic=topic)
        print(f"  过滤前文献{len(web_materials)+len(gate2_report)}篇 → 保留{len(web_materials)}篇，剔除{len(gate2_report)}篇")
        for d in gate2_report[:5]:
            print(f"    剔除：{d.get('title','')[:45]}（{d.get('reason','')}）")
        # 同步更新已验证PMID集合（只保留通过过滤的文献）
        verified_pmids = set()
        for r in web_materials:
            pmid_num = r.get("pmid", "")
            if pmid_num:
                verified_pmids.add(pmid_num)
        print(f"  闸门2通过后已验证PMID集合：{len(verified_pmids)}个（用于后续幻觉检测）")

        if planning and (kb_cards or web_materials):
            web_materials,core_report=supplement_core_evidence(web_materials,topic,persona)
            retrieval_report['core_claim_sources']=core_report

        # Before any model spend, metadata and title placeholders must not count as evidence.
        invalid_literature = [item for item in web_materials if literature_content_issue(item)]
        web_materials = [item for item in web_materials if not literature_content_issue(item)]
        verified_pmids = {item.get("pmid") for item in web_materials if item.get("pmid")}
        # Local cards can be excerpts, but known title-only placeholders are not usable content.
        kb_cards = [card for card in kb_cards if str(card.get("content") or "").strip()
                    and literature_content_issue(card) not in ("title_placeholder", "title_only")]
        if not kb_cards and not web_materials:
            error = ValueError("article_evidence_unavailable_before_model_call")
            error.retrieval_report = retrieval_report
            raise error
        abstract_pack = build_evidence_pack(web_materials)
        web_materials = abstract_pack["records"]
        # 联网素材与本地来源统一编号：正文 [n] 可以指向本地来源，参考文献同样带页码。
        citation_slots = build_citation_slots(web_materials, kb_cards)
        local_slot_cards = [slot["record"] for slot in citation_slots if slot["kind"] == "local"]
        retrieval_report["citation_slots"] = {
            "total": len(citation_slots),
            "web": len(citation_slots) - len(local_slot_cards),
            "local": len(local_slot_cards),
            "local_with_locator": sum(1 for card in local_slot_cards if card.get("locator")),
            "local_without_locator_excluded": sum(
                1 for card in kb_cards if "public_citation" in (card.get("allowed_usages") or [])
                and not card.get("locator")),
            "items": [{"n": slot["n"], "kind": slot["kind"], "ref_id": slot["ref_id"],
                       "page": slot["record"].get("page", ""),
                       "source_file": slot["record"].get("source_file", "")}
                      for slot in citation_slots],
        }
        print(f"  引用编号池：{len(citation_slots)}个（本地 {len(local_slot_cards)} 个，"
              f"其中带页码 {sum(1 for c in local_slot_cards if c.get('locator'))} 个）")
        claim_ledger = build_claim_ledger(kb_cards + web_materials, topic, persona)
        retrieval_report['degraded'] = retrieval_report['local'].get('status')=='failed' or any(
            report.get('status') in ('unavailable','no_usable_content') for report in retrieval_report['web'])
        evidence_gate_report = {"usable_local_cards": len(kb_cards), "usable_web_materials": len(web_materials),
                                "rejected_web_materials": len(invalid_literature), "medical_review_complete": False}

    tracker = {"total": 0, "calls": 0, "local_calls": 0, "cloud_calls": 0,
               "local_total": 0, "cloud_total": 0}

    checkpoint_dir = new_checkpoint_run(OUTPUT_DIR)
    input_context = {'schema_version':'article-input-v1','pipeline_version':PIPELINE_VERSION,
        'topic':topic,'group':group,'audience':persona,'keywords':pubmed_keywords,
        'correction_feedback':correction_feedback,'food_dataset':food_dataset,'planning':planning,
        'fixed_evidence':fixed_evidence_report,
        'retrieval_report':retrieval_report,'claim_ledger':claim_ledger,'web_materials':web_materials,'kb_cards':kb_cards}
    input_sha256 = fingerprint(input_context)
    save_checkpoint(checkpoint_dir,'inputs.json',input_context)
    save_checkpoint(checkpoint_dir,'state.json',{'status':'evidence_ready','pipeline_version':PIPELINE_VERSION})
    gate4_err = None
    article_plan = None
    plan_report = {'origin':'legacy_framework'}
    local_for_drafting = local_slot_cards[:8]
    # 检测Ollama
    print("\n检测Ollama...")
    ollama_ok, ollama_model = check_ollama()
    use_ollama = ollama_ok

    if planning:
        article_plan,plan_report = stage1_build_plan(local_for_drafting,web_materials,claim_ledger,persona,topic,use_ollama,ollama_model,tracker)
        framework = json.dumps(article_plan,ensure_ascii=False,indent=2)
    else:
        framework,gate4_err = gate4_regenerate_framework(kb_cards,persona,topic,use_ollama,ollama_model,tracker,max_retries=2)
        if gate4_err:raise ValueError('legacy_framework_failed')
    save_checkpoint(checkpoint_dir,'plan.json',{'article_plan':article_plan,'plan_report':plan_report,'framework':framework,'tracker':tracker})
    save_checkpoint(checkpoint_dir,'state.json',{'status':'drafting','completed_stages':['evidence','plan'],'tracker':tracker})
    try:
        final_article = stage2_expand(framework,web_materials,persona,topic,tracker,
                                      correction_feedback=correction_feedback,food_dataset=food_dataset,
                                      claim_ledger=claim_ledger,article_plan=article_plan,
                                      local_materials=local_for_drafting,
                                      citation_slots=citation_slots)
        if not final_article:raise ValueError('article_drafting_failed_no_fallback_publication')
    except Exception as error:
        save_checkpoint(checkpoint_dir,'state.json',{'status':'draft_failed','error_type':type(error).__name__,'tracker':tracker})
        error.checkpoint_path=str(checkpoint_dir)
        raise
    save_checkpoint(checkpoint_dir,'raw-draft.md',final_article)
    # 标签笔误修复：只掰正可无歧义判定的分隔符错误（如【CONCLUDE_ALL#】），
    # 原始模型输出已存 raw-draft.md，修复记录进 validation，失败样本仍留证。
    final_article, tag_repairs = repair_tag_typos(final_article)
    if tag_repairs:
        print(f"  ✓ 母稿标签笔误已修复{len(tag_repairs)}处：{tag_repairs}")
    save_checkpoint(checkpoint_dir,'state.json',{'status':'draft_received','tracker':tracker})
    final_article,scope_report=ensure_shared_scope(final_article,article_plan,claim_ledger.get('configured',False))

    # Stage 2.5: PMID双重校验 + 清理（方案A：白名单 + Europe-PMC第二层）
    print("\n--- Stage 2.5: PMID双重校验 + 清理 ---")
    final_article, pmid_report = verify_pmids_in_article(final_article, verified_pmids)
    print(f"  PMID校验：共{pmid_report['total']}个，真实{pmid_report['verified']}个，剔除虚假{len(pmid_report['fake'])}个")
    if pmid_report.get("second_check", 0) > 0:
        print(f"  Europe-PMC第二层复核：{pmid_report['second_check']}个PMID经过二次排查")

    # 清理占位标记（方案C）
    final_article = clean_placeholders(final_article)

    # 参考文献标准化（方案C）：联网 + 本地使用同一编号序列
    final_article = standardize_references(final_article, web_materials, slots=citation_slots)
    print(f"  参考文献标准化完成")

    # META是模型输出，不是来源证据；不得仅凭机构/指南名称追加未检索引用。
    # 保留旧helper供历史兼容，但新母稿链路不调用它。
    print("  - 仅保留材料中的实际引用，不从META自动补官方指南")

    # Stage 2.9: 图表块格式归一（全角冒号 / 制表符 / pie→donut 这类写法差异）
    # 只动格式不动数字，让前端解析稳定；解析不了的内容仍由 stage3 报错
    final_article = normalize_article(final_article)
    final_article,chart_normalization_report=normalize_core_claim_charts(final_article,claim_ledger)
    # 退化 range 图（单行 / 上下界相同 / 与单点混排）在交付前改写成证据表：
    # 这是图表选择层，不是放宽校验——闸门仍按原规则检查正文里剩下的 chart 块。
    final_article,chart_shape_report=repair_degenerate_range_charts(final_article)
    if chart_shape_report["repaired"]:
        print(f"  ✓ 退化 range 图改写为证据表{chart_shape_report['repaired']}处："
              + "；".join(item["reason"] for item in chart_shape_report["items"]))
    # 图表改成表后，后一句"图中区间…"会指空；整篇已无图表时把指代改成"表中"
    final_article,chart_shape_report["deixis_fixed"]=fix_dangling_chart_deixis(final_article)
    # 章节编号：争议区的一级编号改成二级编号，与共识区编号分开（只动编号字符）
    final_article,heading_renumber_report=renumber_debate_headings(final_article)
    if heading_renumber_report["renumbered"]:
        print(f"  ✓ 争议区一级编号改为二级编号{heading_renumber_report['renumbered']}处")

    # 逐句证据槽 + 确定性修文（2026-11-17）。
    # 按绑定结果逐句判定，删除"数字挂不上本句引用 / 数字句无引用 / 泛化表述 /
    # 分句首祈使建议无引用"；范围声明与局限说明保留，避免删掉边界。
    # 不调模型，二次运行必须删除 0 条（幂等）；放在闸门5之前，好让被删句的
    # 参考文献随后由闸门5清掉。
    final_article, sentence_gate_report = apply_sentence_gate(
        final_article, kb_cards + web_materials)
    if sentence_gate_report["removed"]:
        print(f"  ✓ 逐句修文删除无依据句{sentence_gate_report['removed']}处")
        for item in sentence_gate_report["decisions"]:
            print(f"    - [{item['status']}] {item['text'][:60]}")

    # 闸门5：终稿引用自检（正文角标↔文末参考文献一一对应 + 无关文献清理 + 排序）
    print("\n--- 闸门5: 终稿引用自检 ---")
    final_article, gate5_report = gate5_reference_audit(final_article)
    print(f"  正文引用{gate5_report['cited_in_body']}个编号 | 参考文献{gate5_report['ref_total']}条")
    if gate5_report["uncited_removed"]:
        print(f"  剔除未引用无关文献{len(gate5_report['uncited_removed'])}条：")
        for r in gate5_report["uncited_removed"][:3]:
            print(f"    {r}")
    if gate5_report["missing_citations"]:
        print(f"  ⚠ 正文引用了但参考文献缺失的编号：{gate5_report['missing_citations']}")
    print(f"  自检后参考文献{gate5_report['ref_final']}条（已按 指南>立场声明>RCT>综述 排序）")
    local_citation_report = local_citation_audit(final_article, citation_slots)
    print(f"  本地来源引用：参考文献{local_citation_report['local_reference_entries']}条，"
          f"正文引用{local_citation_report['local_references_cited']}条，"
          f"带页码{local_citation_report['entries_with_page']}条")
    
    # 校验必须针对引用清理后的最终稿，避免返回报告与实际正文不一致。
    validation = stage3_validate(final_article, use_ollama, ollama_model, tracker)
    validation["tag_repairs"] = tag_repairs
    validation["sentence_gate"] = sentence_gate_report
    validation["reference_missing"] = gate5_report["missing_citations"]
    paragraph_report = paragraph_claim_report(final_article, claim_ledger)
    claim_review = {key:paragraph_report[key] for key in ('configured','findings','uses','requires_review','clinical_review_complete','coverage_complete')}
    claim_review.update(profile=claim_ledger['profile'],automatic_publication_allowed=False,
                        scope='prose_paragraph_two_core_claims_not_general_entailment')
    validation['paragraph_claim_summary'] = {key:paragraph_report[key] for key in ('article_sha256','status_counts','structure_findings')}
    validation['paragraph_claim_summary']['view_scope_findings'] = paragraph_report['view_scope_report']['findings']
    medical_review=review_medical_interpretation(final_article,kb_cards+web_materials,topic,persona)
    validation["medical_interpretation_review"]=medical_review
    validation["claim_requires_review"] = claim_review["requires_review"] or medical_review.get("requires_review",False)
    validation["claim_review"] = claim_review
    from services.food_evidence import check_article_food_charts
    food_errors = check_article_food_charts(final_article, food_dataset)
    validation["food_evidence_errors"] = food_errors
    core_chart_errors=check_core_claim_charts(final_article,claim_ledger)
    validation["core_claim_chart_errors"]=core_chart_errors
    if core_chart_errors:
        validation["pass"]=False
        validation.setdefault("chart_errors",[]).extend(core_chart_errors)
    if food_errors:
        validation["pass"] = False
        validation.setdefault("chart_errors", []).extend(food_errors)
    from services.article_evidence import unsupported_percentages
    unsupported = unsupported_percentages(final_article,
        [card.get("content", "") for card in kb_cards + web_materials])
    validation["unsupported_percentages"] = unsupported
    if unsupported:
        validation["pass"] = False
        validation.setdefault("structure_errors", []).append(
            "统计比例缺少本次检索证据支持：" + ", ".join(unsupported))
    if gate5_report["missing_citations"]:
        validation["pass"] = False
        validation.setdefault("structure_errors", []).append("正文引用缺少对应参考文献")

    # 论断逐条绑定 + 三档一致性（2026-11-14）。
    # 这里只做机械可判的事：引用编号是否有来源、来源是否存在、来源里有没有这句话的
    # 数字/结论词、来源等级是否允许对外引用。绑定成功不等于审核通过。
    from services.article_claim_binding import bind_article_claims
    claim_binding = bind_article_claims(final_article, kb_cards + web_materials, claim_ledger)
    validation["claim_binding_summary"] = {
        "counts": claim_binding["counts"],
        "coverage": claim_binding["coverage"],
        "hard_fail": claim_binding["hard_fail"],
        "hard_codes": sorted({item["code"] for item in claim_binding["findings"]
                              if item["severity"] == "hard_fail"}),
        "tier_hard_errors": claim_binding["tier_consistency"]["hard_errors"],
        "public_evidence_count": len(claim_binding["public_evidence"]),
        "surface_contradiction": claim_binding["counts"].get("surface_contradiction", 0),
        # P06：三层审核视图。词面对齐不是语义蕴含，模型调用固定为 0；
        # 公开摘要始终是待人工审核，deterministic 通过不等于医学通过。
        "support_layers": claim_binding.get("support_layers"),
        "public_summary": claim_binding.get("public_summary"),
        "sentence_support_model_calls": 0,
        "clinical_review_complete": False,
    }
    if claim_binding["hard_fail"]:
        validation["pass"] = False
        validation.setdefault("structure_errors", []).append(
            "论断与来源绑定失败：" + "、".join(validation["claim_binding_summary"]["hard_codes"]))
    # 缺引用（claim_citation_missing）只进人工审核清单，不在这里判硬失败。
    # 依据 docs/200：段落内没有角标属于编辑规范问题，不是事实错误；
    # 浏览器/发布门禁要求每条人工项都有 accept/reject，未处理完不能上线。
    # 硬失败只留给可机械证明的虚假引用（来源不存在、片段不含数值/结论、等级越权、跨档矛盾）。
    validation["claim_requires_review"] = bool(
        validation.get("claim_requires_review") or claim_binding["review_packet"]["items"])

    # 保存结果（文件名必须安全化：Windows 禁止 ?*:<>|" 等字符，且中文人群名可能混入非法字符）
    safe_group = re.sub(r'[\\/:*?"<>|\r\n\t]', '_', group or "default").strip()
    if not safe_group:
        safe_group = "default"
    output_file = str(checkpoint_dir / f"{safe_group}_v32_pipeline.txt")
    result = {
        "article": final_article,
        "checkpoint_path": str(checkpoint_dir),
        "checkpoint_id": checkpoint_dir.name,
        "input_sha256": input_sha256,
        "pipeline_version": PIPELINE_VERSION,
        "framework": framework,
        "article_plan": article_plan,
        "plan_report": plan_report,
        "scope_report": scope_report,
        "chart_normalization_report": chart_normalization_report,
        "chart_shape_report": chart_shape_report,
        "heading_renumber_report": heading_renumber_report,
        "sentence_gate": sentence_gate_report,
        "generation_strategy": "evidence_plan_then_single_draft" if planning else "legacy_framework_then_expansion",
        "validation": validation,
        "tracker": tracker,
        "output_file": output_file,
        "gate2_report": gate2_report,
        "gate3_report": gate3_report,
        "gate5_report": gate5_report,
        "citation_slots": citation_slots,
        "local_citation_report": local_citation_report,
        "evidence_gate_report": evidence_gate_report,
        "fixed_evidence": fixed_evidence_report,
        "retrieval_report": retrieval_report,
        "article_topic_report": {"profile":local_topic_report["profile"], "configured":local_topic_report["configured"], "local":local_topic_report, "web_dropped":gate2_report},
        "evidence_pack_report": abstract_pack["report"],
        "claim_ledger": claim_ledger,
        "claim_review": claim_review,
        "medical_interpretation_review": medical_review,
        "paragraph_claim_report": paragraph_report,
        "claim_binding": claim_binding,
        "evidence": {
            "kb_cards": kb_cards,
            "web_materials": web_materials,
            "keywords": pubmed_keywords,
            "food_dataset": food_dataset,
        },
    }
    save_checkpoint(checkpoint_dir,'validated-result.json',result)
    save_checkpoint(checkpoint_dir,'state.json',{'status':'validated','tracker':tracker})
    with open(output_file, "w", encoding="utf-8") as f:
        f.write(f"{'='*70}\n")
        f.write(f"v3.2 双模型流水线生成（五道质量闸门）\n")
        f.write(f"人群：{group} | 主题：{topic}\n")
        f.write(f"时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
        f.write(f"Ollama：{'✓ '+ollama_model if use_ollama else '✗ 降级云端'}\n")
        f.write(f"知识库卡片：{gate3_report['original']}张 → 闸门3预处理后{gate3_report['after_screen']}张\n")
        f.write(f"联网文献：闸门2过滤后{len(web_materials)}篇（来源：{literature_sources or '网络不可达'}；剔除{len(gate2_report)}篇无关文献）\n")
        f.write(f"Token估算：{tracker['total']}（本地{tracker['local_calls']}次+云端{tracker['cloud_calls']}次）\n")
        f.write(f"闸门1 PMID校验：共{pmid_report['total']}个，真实{pmid_report['verified']}个，剔除虚假{len(pmid_report['fake'])}个\n")
        if pmid_report.get("second_check", 0) > 0:
            f.write(f"Europe-PMC第二层复核：{pmid_report['second_check']}个PMID二次排查\n")
        f.write(f"Stage1计划：{plan_report}\n" if planning else f"闸门4 Stage1完整性：{'通过' if not gate4_err else gate4_err}\n")
        f.write(f"闸门5 引用自检：正文引用{gate5_report['cited_in_body']}个编号，参考文献{gate5_report['ref_final']}条，剔除未引用{len(gate5_report['uncited_removed'])}条\n")
        f.write(f"格式校验：{'通过' if validation['pass'] else '有问题'}\n")
        f.write(f"图表校验：{validation.get('chart_total', 0)} 个"
                f"，错误{len(validation.get('chart_errors', []))}处"
                f"，提醒{len(validation.get('chart_warnings', []))}处\n")
        for ce in validation.get("chart_errors", []):
            f.write(f"  ✗ {ce}\n")
        for cw in validation.get("chart_warnings", []):
            f.write(f"  - {cw}\n")
        f.write(f"{'='*70}\n\n")
        f.write(final_article)
        f.write(f"\n\n{'='*70}\n")
        f.write(f"Stage 1 框架（本地生成）\n")
        f.write(f"{'='*70}\n\n")
        f.write(framework)
        f.write(f"\n\n{'='*70}\n")
        f.write(f"素材详情\n")
        f.write(f"{'='*70}\n\n")
        f.write(f"【知识库卡片】（每张卡片均标注真实来源，便于溯源核查）\n")
        for i, c in enumerate(kb_cards):
            source = c.get("source_channel", "") or "未知来源"
            line = f"[{i+1}] {c.get('title','')}（{c.get('group','')}）｜ 来源：{source}"
            if c.get("sub_group"):
                line += f"｜ 细分人群：{c['sub_group']}"
            if c.get("source_url"):
                line += f"｜ 链接：{c['source_url']}"
            elif c.get("journal"):
                line += f"｜ {c['journal']}"
            if c.get("pubdate"):
                line += f"（{c['pubdate']}）"
            if c.get("orig_title") and c["orig_title"] != c.get("title", ""):
                line += f"｜ 原文：{c['orig_title'][:60]}"
            if c.get("ingest_time"):
                line += f"｜ 入库：{c['ingest_time'][:10]}"
            f.write(line + "\n")
        f.write(f"\n【联网新文献】\n")
        for i, m in enumerate(web_materials):
            if m.get("pmid"):
                display_id = f"PMID:{m['pmid']}"
            elif m.get("doi"):
                display_id = f"DOI:{m['doi']}"
            else:
                display_id = m.get("id", "")
            f.write(f"[{i+1}] {m.get('title','')}（{display_id}｜来源：{m.get('source_api','')}）\n")
    
    # 汇总
    print(f"\n{'='*70}")
    print(f"流水线完成（五道质量闸门）")
    print(f"{'='*70}")
    print(f"终稿长度：{len(final_article)}字")
    print(f"闸门3知识库预处理：{gate3_report['original']}→{gate3_report['after_screen']}张（剔除{len(gate3_report['dropped'])}张）")
    print(f"闸门2文献过滤：保留{len(web_materials)}篇，剔除{len(gate2_report)}篇")
    print(f"Token估算：{tracker['total']}（本地{tracker['local_calls']}+云端{tracker['cloud_calls']}）")
    print(f"闸门1 PMID校验：共{pmid_report['total']}个，真实{pmid_report['verified']}个，剔除虚假{len(pmid_report['fake'])}个")
    if pmid_report.get("second_check", 0) > 0:
        print(f"Europe-PMC第二层复核：{pmid_report['second_check']}个PMID二次排查")
    print(f"闸门5 引用自检：剔除未引用{len(gate5_report['uncited_removed'])}条，参考文献{gate5_report['ref_final']}条")
    print(f"格式校验：{'通过' if validation['pass'] else '有问题'}")
    print(f"结果已保存：{output_file}")
    
    return result


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="v3.2 双模型流水线 — 母稿生成")
    parser.add_argument("--group", default="青少年", help="人群分组（普通人/健身用户/孕妇/青少年/老年人/糖尿病患者）")
    parser.add_argument("--persona", default=None, help="目标人群标签，默认与group相同")
    parser.add_argument("--topic", default="青少年补钙与身高发育的营养策略", help="文章主题")
    parser.add_argument("--keywords", nargs="+", default=None, help="PubMed搜索关键词，多个用空格分隔")
    args = parser.parse_args()

    persona = args.persona or args.group

    keywords = args.keywords or DEFAULT_KEYWORDS_BY_GROUP.get(args.group, DEFAULT_KEYWORDS_BY_GROUP["普通人"])

    print(f"参数：group={args.group} | persona={persona} | topic={args.topic}")
    print(f"搜索关键词：{keywords}")

    result = run_pipeline(
        group=args.group,
        persona=persona,
        topic=args.topic,
        pubmed_keywords=keywords
    )
