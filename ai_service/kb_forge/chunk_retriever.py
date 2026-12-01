# -*- coding: utf-8 -*-
"""Chunk 级检索器（T7）。

为什么不用现有的 ShadowRetriever
--------------------------------
`kb_forge/shadow_retrieval.py` 的 `ShadowRetriever` 是为另一套语料设计的：
它按 `collection_name` 分组、靠 `aliases` 匹配，输入是 registry 格式。

而 T7 的语料是 **2746 个 chunk**，id 形如 `01_基础标准/05_术语表.md#优质蛋白`，
题库的 `relevant_ids` 就是这种格式，要求**精确命中 chunk id**。

硬把 chunk 塞进 registry 会有很多语义不匹配（collection 是什么？
aliases 填什么？），所以单独写一个。

算法：BM25 + 中文 bigram
------------------------
中文没有空格，用 bigram（相邻两字）做索引单元：

    优质蛋白 → 优质 / 质蛋 / 蛋白

好处是不依赖分词器（不用装 jieba），对短查询效果好。
代价是索引变大（约 2 倍字符数），2746 个 chunk 完全可以接受。

BM25 参数用业界默认值 k1=1.5 / b=0.75，没有针对本语料调参 ——
调参会让 Hit@5 失去"首次评测"的意义（那是拿测试集调参）。

不做的
------
- **不做向量检索**：需要 embedding 模型和 GPU，且没有基线可比
- **不做同义词扩展**：会让"命中"变得难以解释
- **不调 BM25 参数**：见上

这些都能加，但要作为独立的对照组，不能混进基线。
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Tuple

# 中文 bigram + 连续的 ASCII 词（英文缩写、数字）
RE_ASCII_WORD = re.compile(r"[A-Za-z][A-Za-z0-9\-\.]*")
RE_CJK = re.compile(r"[\u4e00-\u9fff]")
RE_PUNCT = re.compile(r"[^\w\u4e00-\u9fff]+")

# BM25 默认参数，不调
K1 = 1.5
B = 0.75

# 长内容被切开时 id 带的段号后缀（见 scripts/build_kb_chunks.PART_SUFFIX）。
# 去重时把它去掉，让同一节的多段合并成一条。
RE_PART_SUFFIX = re.compile(r"#part\d+$")


def tokenize(text: str) -> List[str]:
    """切成 bigram + ASCII 词。

    为什么用 bigram 而不是单字：
    - 单字噪声大（"的"、"是"到处都是），IDF 拉不开差距
    - bigram 已经能表达大部分中文词组，且不需要分词器

    为什么保留 ASCII 词整体：
    "PDCAAS"、"GI"、"CKD" 这些缩写如果拆成 bigram 会碎掉，
    而且它们在营养文献里是高区分度的关键词。
    """
    if not text:
        return []
    t = RE_PUNCT.sub(" ", text)
    tokens: List[str] = []

    for w in RE_ASCII_WORD.findall(t):
        if len(w) >= 2:
            tokens.append(w.lower())

    cjk_runs = re.findall(r"[\u4e00-\u9fff]+", t)
    for run in cjk_runs:
        if len(run) == 1:
            tokens.append(run)
            continue
        for i in range(len(run) - 1):
            tokens.append(run[i:i + 2])
    return tokens


@dataclass
class ScoredChunk:
    id: str
    path: str
    anchor: str
    text: str
    score: float


class ChunkRetriever:
    """BM25 检索。构建一次索引，多次查询。"""

    def __init__(self, chunks: Iterable[Any]):
        """@param chunks 需有 id / path / anchor / text 属性（或同名字典键）"""
        self.chunks: List[Dict[str, Any]] = []
        for c in chunks:
            if isinstance(c, dict):
                self.chunks.append(c)
            else:
                self.chunks.append({
                    "id": c.id, "path": c.path, "anchor": c.anchor, "text": c.text,
                })

        self._tfs: List[Counter] = []
        self._lens: List[int] = []
        self._df: Dict[str, int] = defaultdict(int)
        self._postings: Dict[str, List[Tuple[int, int]]] = defaultdict(list)

        for idx, c in enumerate(self.chunks):
            # 索引 anchor 也拼进去：定位串本身就是最好的描述
            body = f"{c.get('anchor','')} {c.get('text','')}"
            toks = tokenize(body)
            tf = Counter(toks)
            self._tfs.append(tf)
            self._lens.append(len(toks))
            for tok, n in tf.items():
                self._df[tok] += 1
                self._postings[tok].append((idx, n))

        self._n = len(self.chunks)
        self._avg_len = (sum(self._lens) / self._n) if self._n else 0.0

    # ---------------- 检索 ----------------

    def _idf(self, token: str) -> float:
        df = self._df.get(token, 0)
        if df == 0:
            return 0.0
        # BM25 的 idf，加 0.5 平滑，避免负值
        return math.log(1 + (self._n - df + 0.5) / (df + 0.5))

    def search(self, query: str, top_k: int = 5, *,
               anchor_boost: float = 0.0,
               dedup: str = "part") -> List[ScoredChunk]:
        """返回得分最高的 top_k 个 chunk。

        @param anchor_boost 锚点加权系数，0 = 纯 BM25（基线）。
               大于 0 时，查询词出现在 chunk 的 anchor 里会加分。

        @param dedup 去重口径：
               `"id"`     同 id 才去重（长内容切开后 id 带 `#partN`，各算一条）
               `"part"`   同 id 但**忽略 `#partN`**：同一节的多段合并成一条，
                          同文件里的同名 anchor（`#2`/`#3`）仍算不同条 ← 默认
               `"anchor"` 同 (path, anchor) 去重，同名 anchor 也合并

        **为什么默认 0**：18.5% 的基线是纯 BM25 测出来的。
        把 anchor_boost 默认打开，基线就不成立了 —— 后面没法证明改进是真的。
        加权作为独立对照，要显式传参才生效。
        """
        if not self._n:
            return []
        qtoks = tokenize(query)
        if not qtoks:
            return []

        scores: Dict[int, float] = defaultdict(float)
        for tok in set(qtoks):
            idf = self._idf(tok)
            if idf <= 0:
                continue
            for idx, tf in self._postings.get(tok, ()):
                dl = self._lens[idx] or 1
                denom = tf + K1 * (1 - B + B * dl / (self._avg_len or 1))
                scores[idx] += idf * (tf * (K1 + 1)) / denom

        # 锚点加权：查询词命中 anchor 说明"这段就是在讲这个"。
        #
        # 为什么需要：BM25 只看词频，一段 2000 字的长文里"蛋白质"出现 10 次，
        # 会比一段 50 字、标题就叫"蛋白质推荐量"的 chunk 得分更高 ——
        # 但后者才是用户要的。
        if anchor_boost > 0 and scores:
            peak = max(scores.values()) or 1.0
            qset = set(qtoks)
            for idx in list(scores.keys()):
                anchor_toks = set(tokenize(self.chunks[idx].get("anchor", "")))
                if not anchor_toks:
                    continue
                overlap = len(qset & anchor_toks) / max(len(qset), 1)
                if overlap:
                    # 用 BM25 的峰值做归一化，让两路分数在同一量级
                    scores[idx] += anchor_boost * overlap * peak

        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)

        # **按 id 去重**：长页会按段落切成多个 chunk，但 id 都是 `path#page=N`。
        # 不去重的话，top5 可能被同一页的 5 个段落占满，
        # 把其他文档的结果全挤掉 —— 那不是"找到了 5 条证据"，是"找到了一页"。
        #
        # `dedup="anchor"` 时按 (path, anchor) 去重，把 `#partN` 切开的多段
        # 合并成一条。切细之后必须用这个口径，否则 17 万字那一节切出的
        # 几百段会把 top5 全部占满。
        out: List[ScoredChunk] = []
        seen: set = set()
        for idx, sc in ranked:
            c = self.chunks[idx]
            cid = c["id"]
            if dedup == "anchor":
                key = (c.get("path", ""), c.get("anchor", ""))
            elif dedup == "part":
                key = RE_PART_SUFFIX.sub("", cid)
            else:
                key = cid
            if key in seen:
                continue
            seen.add(key)
            out.append(ScoredChunk(
                id=cid, path=c.get("path", ""), anchor=c.get("anchor", ""),
                text=c.get("text", ""), score=round(sc, 4),
            ))
            if len(out) >= top_k:
                break
        return out

    def stats(self) -> Dict[str, Any]:
        return {
            "chunks": self._n,
            "avg_tokens": round(self._avg_len, 1),
            "vocab": len(self._df),
            "bm25": {"k1": K1, "b": B},
        }
