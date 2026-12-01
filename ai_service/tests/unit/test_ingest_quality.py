"""C 方案自动入库的质检闸门测试。

背景（线上 17 条污染模板的根因）
--------------------------------
orchestrator.chat 会把历史对话拼进 question 再往下传
（``[历史对话]\\n…\\n[当前问题]\\n{message}``），而 C 方案自动入库
（``_build_ingest_doc``）直接用这个 question 构建模板 —— 模板的
【用户问题】于是变成"[历史对话]/用户: 你好/助手: …"。
线上已有 17 条这种污染，其中"你好""对话开始""???"都进了库。

这些测试钉住两层防护：
1. ``_clean_question`` —— 入库/去重查询前剥离历史前缀；
2. ``_is_substantive_question`` + ``_build_ingest_doc`` 返回 None ——
   无实质内容拒绝入库。
"""

from services.mode_router import mode_router as mr


# ----------------------------------------------------------------------
# ① 历史前缀剥离
# ----------------------------------------------------------------------

def test_clean_question_strips_history_prefix():
    q = "[历史对话]\n用户: 你好\n助手: 你好！\n\n[当前问题]\n糖尿病人可以吃西瓜吗"
    assert mr._clean_question(q) == "糖尿病人可以吃西瓜吗"


def test_clean_question_handles_history_without_current_marker():
    q = "[历史对话]\n用户: 前面聊过\n\n现在问降压药"
    cleaned = mr._clean_question(q)
    assert "[历史对话]" not in cleaned
    assert "现在问降压药" in cleaned


def test_clean_question_passes_through_plain_question():
    assert mr._clean_question("孕期可以喝红酒吗") == "孕期可以喝红酒吗"
    assert mr._clean_question("") == ""


def test_build_match_query_uses_cleaned_question():
    """去重查询也不能用污染 query（模板的【用户问题】是干净的问题）。"""
    q = "[历史对话]\n用户: 你好\n\n[当前问题]\n高血压可以停药吗"
    query = mr._build_match_query("qa", question=q)
    assert "[历史对话]" not in query
    assert "高血压可以停药吗" in query


# ----------------------------------------------------------------------
# ② 实质内容质检
# ----------------------------------------------------------------------

def test_substantive_question_accepts_real_questions():
    assert mr._is_substantive_question("糖尿病人可以吃西瓜吗")
    assert mr._is_substantive_question("BMI 偏低如何增重")


def test_substantive_question_rejects_greetings_and_noise():
    """线上真实污染样本逐个钉死。"""
    for noise in ("你好", "你好，请介绍一下", "对话开始", "???,???",
                  "Hello", "   ", "。。。", "啊啊啊"):
        assert not mr._is_substantive_question(noise), (
            f"无实质内容的问题应被拒绝：{noise!r}")


def test_build_ingest_doc_rejects_non_substantive_qa():
    """qa 问题无实质内容 → _build_ingest_doc 返回 None（调用方跳过入库）。"""
    built = mr._build_ingest_doc(
        "qa", "这是一段完整的回答内容，足够长。",
        question="[历史对话]\n助手: 对话开始\n用户: 你好",
        user_profile={"crowd_type": "普通人"},
    )
    assert built is None, "污染问题不得入库"


def test_build_ingest_doc_cleans_question_when_accepting():
    """能入库的模板，【用户问题】必须是剥离后的干净问题。"""
    built = mr._build_ingest_doc(
        "qa", "西瓜含糖量约6%，糖尿病患者每次建议不超过200g。",
        question="[历史对话]\n用户: 你好\n\n[当前问题]\n糖尿病人可以吃西瓜吗",
        user_profile={"crowd_type": "糖尿病"},
    )
    assert built is not None
    doc, meta, cid = built
    assert "[历史对话]" not in doc, "入库文档不得带历史前缀"
    assert "【用户问题】糖尿病人可以吃西瓜吗" in doc
    assert "对话开始" not in doc


def test_build_ingest_doc_non_qa_unaffected():
    """非 qa 类的入库构造不受质检影响（它们不依赖 question）。"""
    result = {"goal": "增重", "total_calories": "2000",
              "daily_plan": {"breakfast": "燕麦奶昔"},
              "nutrition_breakdown": {"protein": "125g"},
              "tips": ["多餐"], "avoided_foods": [], "replaced_foods": []}
    built = mr._build_ingest_doc("diet_plan", result,
                                 user_profile={"crowd_type": "健身人群"},
                                 goal="增重")
    assert built is not None, "结构化功能不应被 qa 质检挡住"
    doc, meta, cid = built
    assert "饮食方案" in doc
