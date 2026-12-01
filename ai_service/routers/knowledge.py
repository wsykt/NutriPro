"""知识库管理 API 路由

由原 main.py 拆分而来，对应以下业务域：
- 知识库统计（/api/v1/knowledge/stats）
- 知识库自学习：文档摄入（/api/v1/knowledge/ingest，含 _chunk_document 分块工具）
- 文档列表（/api/v1/knowledge/list）
- RAG 素材热度统计（/api/v1/knowledge/log-usage、/api/v1/knowledge/hot-stat）
- 知识库自学习：联网获取权威资料并入库（/api/v1/knowledge/acquire，
  含 _AUTHORITATIVE_DOMAINS / _web_search_authoritative / _fetch_and_ingest）
"""

from datetime import datetime
import logging

from fastapi import APIRouter
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)

# 统一检索服务入口（消除对 vector.retriever 的直接依赖）
from services.retrieval_service import (
    get_knowledge_stats, ingest_document, list_documents
)

# 统一响应包装
from utils.response_utils import success_response, error_response

# 护栏统一出口：知识库是可写内容，入库前需做提示词注入筛查（防投毒）
from guardrails import guard_input

router = APIRouter()


# ============================================================
# 食物库缓存刷新
# ============================================================

@router.post("/api/v1/knowledge/refresh-food-cache")
async def refresh_food_cache():
    """强制刷新 AI 侧的食物库缓存，返回加载到的条数。

    为什么需要这个端点：食物库缓存有 10 分钟 TTL（``_CACHE_TTL_SEC``），
    后台修完 ``health.db.food`` 后要么等 TTL，要么重启服务。有了它，
    修库脚本跑完调一下就能立刻生效。
    """
    from agent import nlu_parser
    count = nlu_parser.refresh_food_cache()
    return {"refreshed": True, "food_count": count}


# ============================================================
# 知识库统计
# ============================================================

@router.get("/api/v1/knowledge/stats")
async def knowledge_stats():
    """知识库统计：真实数据驱动的丰富统计

    返回 ChromaDB 向量知识库 + SQLite 食物数据库的完整统计信息，
    所有数据均来自实际存储，无静态占位数据。
    """
    import os
    from utils.sqlite_utils import get_conn

    # ---- 1. ChromaDB 向量知识库统计 ----
    kb_stats = get_knowledge_stats()

    # ---- 2. 食物数据库统计 ----
    food_stats = {"total": 0, "categories": {}, "avg_nutrition": {}, "priority_distribution": {}}
    # 检查多个可能的路径
    # 注：本模块位于 routers/ 子目录，文件基准目录为 ai_service/（原 main.py 所在目录），
    # 因此路径基准需用 os.path.dirname(os.path.dirname(__file__)) 保持与原实现指向相同的真实文件。
    _base = os.path.dirname(os.path.dirname(__file__))
    # (路径, 是否只读)：health.db 的写权属于 Java 后端（唯一写入方，带审核与审计），
    # AI 侧只能只读打开——否则一次误写就绕过 Java 直接污染业务库。
    possible_sources = [
        (os.path.join(_base, "data", "food.db"), False),
        (os.path.join(_base, "..", "backend-health", "data", "health.db"), True),
    ]
    db_path = None
    db_readonly = False
    for p, ro in possible_sources:
        if os.path.exists(p):
            sz = os.path.getsize(p)
            if sz > 100:  # 非空文件
                db_path, db_readonly = p, ro
                break
    if db_path:
        conn = None
        try:
            conn = get_conn(db_path, readonly=db_readonly)
            cur = conn.cursor()
            # 查表名
            cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
            tables = cur.fetchall()
            for tname_row in tables:
                tname = tname_row[0]
                # 尝试找 food 表
                if tname in ("food", "foods", "food_item"):
                    # 检查是 category 还是 food_category
                    cur.execute("PRAGMA table_info([{}])".format(tname))
                    col_names = [c[1] for c in cur.fetchall()]
                    cat_col = "food_category" if "food_category" in col_names else "category" if "category" in col_names else None
                    # 总记录数
                    cur.execute("SELECT COUNT(*) FROM [{}]".format(tname))
                    food_stats["total"] = cur.fetchone()[0]
                    # 分类分布
                    if cat_col:
                        try:
                            cur.execute("SELECT [{}], COUNT(*) FROM [{}] GROUP BY [{}] ORDER BY COUNT(*) DESC".format(
                                cat_col, tname, cat_col))
                            food_stats["categories"] = {r[0]: r[1] for r in cur.fetchall()}
                        except Exception as e:
                            logger.debug("食物库分类分布统计失败 (%s): %s", db_path, e)
                    # 平均营养值
                    try:
                        cur.execute("SELECT AVG(calorie), AVG(protein), AVG(fat), AVG(carb), AVG(diet_fiber) FROM [{}]".format(tname))
                        avg = cur.fetchone()
                        if avg:
                            food_stats["avg_nutrition"] = {
                                "calorie": round(avg[0], 1) if avg[0] else 0,
                                "protein": round(avg[1], 1) if avg[1] else 0,
                                "fat": round(avg[2], 1) if avg[2] else 0,
                                "carb": round(avg[3], 1) if avg[3] else 0,
                                "diet_fiber": round(avg[4], 1) if avg[4] else 0,
                            }
                    except Exception as e:
                        logger.debug("食物库平均营养统计失败 (%s): %s", db_path, e)
                    # 各类别平均热量
                    if cat_col:
                        try:
                            cur.execute("SELECT [{}], AVG(calorie) FROM [{}] GROUP BY [{}] ORDER BY AVG(calorie) DESC".format(
                                cat_col, tname, cat_col))
                            food_stats["category_avg_calorie"] = {r[0]: round(r[1], 1) for r in cur.fetchall()}
                        except Exception as e:
                            logger.debug("食物库分类平均热量统计失败 (%s): %s", db_path, e)
                    break
        except Exception as e:
            logger.warning("食物库统计失败 (%s, readonly=%s): %s", db_path, db_readonly, e)
            food_stats["error"] = str(e)
        finally:
            if conn is not None:
                conn.close()

    return success_response(
        vector_db={
            "total_docs": kb_stats["total_docs"],
            "categories": kb_stats["categories"],
            "sources": kb_stats["sources"],
            "crowd_distribution": kb_stats["crowd_distribution"],
            "content_stats": kb_stats["content_stats"],
            "sample_entries": kb_stats["sample_entries"],
            "collections": kb_stats.get("collections", {}),
        },
        food_db=food_stats,
        timestamp=datetime.now().isoformat(),
    )


# ============================================================
# 知识库自学习：文档摄入接口
# ============================================================

@router.post("/api/v1/knowledge/ingest")
async def knowledge_ingest(data: dict):
    """Legacy direct writes are retired; source review must precede publication."""
    return JSONResponse(status_code=410, content={
        "success": False, "code": "LEGACY_KNOWLEDGE_WRITE_DISABLED",
        "message": "旧版直接入库入口已停用，请使用来源登记与待审批次流程",
        "ingested": 0, "candidate_created": False, "publication_allowed": False,
    })


def _chunk_document(text, chunk_size=600, overlap=100):
    """将长文本分块：优先按段落分割，段落过长则按句号分割"""
    if not text or not text.strip():
        return []

    # 清理文本
    text = text.strip()
    chunks = []

    # 1. 按双换行分割段落
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]

    current_chunk = ""
    for para in paragraphs:
        # 如果单个段落就超过 chunk_size，按句号分割
        if len(para) > chunk_size:
            # 先保存当前累积的内容
            if current_chunk:
                chunks.append(current_chunk)
                current_chunk = ""

            # 按句号分割长段落
            sentences = para.replace("。", "。\n").replace("！", "！\n").replace("？", "？\n").split("\n")
            for sent in sentences:
                sent = sent.strip()
                if not sent:
                    continue
                if len(current_chunk) + len(sent) <= chunk_size:
                    current_chunk += sent
                else:
                    if current_chunk:
                        chunks.append(current_chunk)
                        # 保留 overlap 重叠
                        if overlap > 0 and len(current_chunk) > overlap:
                            current_chunk = current_chunk[-overlap:] + sent
                        else:
                            current_chunk = sent
                    else:
                        # 单句就超过 chunk_size，强制截断
                        chunks.append(sent[:chunk_size])
                        current_chunk = sent[chunk_size - overlap:] if overlap > 0 else ""
        else:
            # 短段落，尝试累积
            if len(current_chunk) + len(para) + 2 <= chunk_size:
                current_chunk += ("\n\n" if current_chunk else "") + para
            else:
                if current_chunk:
                    chunks.append(current_chunk)
                current_chunk = para

    # 最后一块
    if current_chunk:
        chunks.append(current_chunk)

    # 过滤过短的块（少于20字）
    chunks = [c for c in chunks if len(c.strip()) >= 20]

    return chunks


@router.get("/api/v1/knowledge/list")
async def knowledge_list(limit: int = 50):
    """列出知识库中的文档（最近写入的）"""
    try:
        data = list_documents(limit)
        docs = data["documents"]
        metas = data["metadatas"]
        ids = data["ids"]

        entries = []
        for i in range(len(docs)):
            entries.append({
                "id": ids[i] if i < len(ids) else "",
                "content_preview": docs[i][:200] + "..." if len(docs[i]) > 200 else docs[i],
                "metadata": metas[i] if i < len(metas) else {},
            })

        return success_response(
            total=data["total"],
            returned=len(entries),
            entries=entries,
        )
    except Exception as e:
        return error_response(message=f"查询失败: {str(e)}", code=500, detail="LIST_ERROR")


# ============================================================
# RAG 素材热度统计
# ============================================================

_kb_usage_records = []  # RAG 检索使用记录
_MAX_KB_USAGE_RECORDS = 500


@router.post("/api/v1/knowledge/log-usage")
async def knowledge_log_usage(data: dict):
    """记录 RAG 检索使用情况（不自动入库，仅统计热度）"""
    query = data.get("query", "")
    scenario = data.get("scenario", "")
    target_crowd = data.get("target_crowd", "")

    _kb_usage_records.append({
        "query": query[:100],
        "scenario": scenario,
        "target_crowd": target_crowd,
        "timestamp": datetime.now().isoformat(),
    })

    # 控制内存
    if len(_kb_usage_records) > _MAX_KB_USAGE_RECORDS:
        _kb_usage_records[:] = _kb_usage_records[-_MAX_KB_USAGE_RECORDS:]

    return {"success": True, "total_records": len(_kb_usage_records)}


@router.get("/api/v1/knowledge/hot-stat")
async def knowledge_hot_stat():
    """RAG 素材热度统计报表：帮助管理员识别知识缺口，定向补充文档"""
    from collections import Counter

    total = len(_kb_usage_records)
    if total == 0:
        return {
            "total_queries": 0,
            "message": "暂无 RAG 使用记录",
            "top_queries": [],
            "scenario_distribution": {},
            "crowd_distribution": {},
        }

    # 热门检索词 Top 10
    query_counter = Counter(r["query"] for r in _kb_usage_records if r.get("query"))
    top_queries = [{"query": q, "count": c} for q, c in query_counter.most_common(10)]

    # 场景分布
    scenario_counter = Counter(r.get("scenario", "unknown") for r in _kb_usage_records)
    scenario_dist = dict(scenario_counter.most_common())

    # 人群分布
    crowd_counter = Counter(r.get("target_crowd", "通用") for r in _kb_usage_records)
    crowd_dist = dict(crowd_counter.most_common())

    return {
        "total_queries": total,
        "top_queries": top_queries,
        "scenario_distribution": scenario_dist,
        "crowd_distribution": crowd_dist,
        "recent_records": _kb_usage_records[-10:],
    }


# ============================================================
# 知识库自学习：联网获取权威资料并入库
# ============================================================

# 权威域名白名单（优先抓取这些来源的内容）
_AUTHORITATIVE_DOMAINS = [
    "gov.cn", "nhc.gov.cn", "chinacdc.cn",           # 政府/卫健委/CDC
    "who.int", "fao.org",                              # 国际组织
    "pubmed.ncbi.nlm.nih.gov", "ncbi.nlm.nih.gov",    # PubMed
    "edu.cn",                                          # 教育机构
    "cma.org.cn", "cns.org.cn",                       # 中华医学会/营养学会
    "nature.com", "sciencedirect.com", "springer.com", # 学术期刊
    "dietaryguidelines.org",                           # 膳食指南
    "chinanutri.cn",                                   # 中国营养学会
]


@router.post("/api/v1/knowledge/acquire")
async def knowledge_acquire(data: dict):
    """Legacy direct writes are retired; source review must precede publication."""
    return JSONResponse(status_code=410, content={
        "success": False, "code": "LEGACY_KNOWLEDGE_WRITE_DISABLED",
        "message": "旧版直接入库入口已停用，请使用来源登记与待审批次流程",
        "ingested": 0, "candidate_created": False, "publication_allowed": False,
    })


def _web_search_authoritative(query, max_results=3):
    """使用 duckduckgo 搜索权威来源内容（带 fallback）"""
    try:
        from duckduckgo_search import DDGS
        results = []
        with DDGS() as ddgs:
            # 搜索时附加"权威"关键词提升质量
            enhanced_query = f"{query} 营养 指南 OR 研究 OR 官方"
            for r in ddgs.text(enhanced_query, max_results=max_results * 3):
                url = r.get("href", "") or r.get("url", "")
                title = r.get("title", "")
                body = r.get("body", "") or r.get("snippet", "")
                if not url:
                    continue
                # 优先选择权威域名
                is_authoritative = any(domain in url for domain in _AUTHORITATIVE_DOMAINS)
                results.append({
                    "url": url,
                    "title": title,
                    "snippet": body[:200],
                    "is_authoritative": is_authoritative,
                })
        # 权威来源优先排序
        results.sort(key=lambda x: not x["is_authoritative"])
        return results[:max_results]
    except ImportError:
        # duckduckgo_search 未安装，返回空（管理员可手动提供URL）
        return []
    except Exception:
        return []


async def _fetch_and_ingest(url, target_crowd, source_title=""):
    """Legacy direct writes are retired; source review must precede publication."""
    return JSONResponse(status_code=410, content={
        "success": False, "code": "LEGACY_KNOWLEDGE_WRITE_DISABLED",
        "message": "旧版直接入库入口已停用，请使用来源登记与待审批次流程",
        "ingested": 0, "candidate_created": False, "publication_allowed": False,
    })
