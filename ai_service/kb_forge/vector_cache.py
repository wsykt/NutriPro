# -*- coding: utf-8 -*-
"""向量缓存：指纹必须覆盖**实际送进模型的文本**。

为什么重写
----------
修之前有两处缓存，各自漏了不同的东西：

| 位置 | 旧判据 | 漏什么 |
|---|---|---|
| `scripts/ingest_kb_v5.py` | `sha1(join(chunk.id))` | 正文改了、id 没改 → 照样命中 |
| `scripts/eval_semantic.py` | `vec.shape[0] == len(chunks)` | 连 id 都不看，条数一样就用旧向量 |

两处都会造成同一个后果：**提取/切分优化被旧向量抵消** —— 你改了正文，
跑评测还是旧结果，于是以为改动没效果。

指纹覆盖什么
------------
1. 每一条**实际编码的字符串**（长度前缀 + 内容），顺序敏感
2. 模型身份（路径 + 配置文件内容 + 权重文件大小/修改时间）
3. 编码设置（是否归一化、查询前缀还是文档无前缀）
4. 缓存格式版本

不覆盖什么（明确写出来，不假装覆盖了）
--------------------------------------
**权重文件内容**不哈希。bge-base 权重约 400MB，每次跑都算会让
"缓存加速"变成"缓存拖慢"。大小 + mtime 能抓到"同路径换了模型"这种
实际操作；要更严谨就换目录名，别原地覆盖权重。

长度前缀为什么必须有
--------------------
朴素拼接有歧义：`["ab", "c"]` 和 `["a", "bc"]` 拼出来都是 `abc`。
加了 8 字节大端长度前缀，两种输入指纹不同。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

CACHE_FORMAT = 'vec-cache-v2'

# 模型身份只哈希这些小文件；权重单独用 size/mtime 记
_MODEL_CONFIG_FILES = (
    'config.json',
    'modules.json',
    'config_sentence_transformers.json',
    'sentence_bert_config.json',
    'tokenizer_config.json',
    'special_tokens_map.json',
)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as fh:
        for block in iter(lambda: fh.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def model_descriptor(model_dir: str | Path) -> Dict[str, Any]:
    """模型身份描述。缺文件不报错，如实记录缺失。"""
    d = Path(model_dir)
    desc: Dict[str, Any] = {'model_dir': str(d).replace('\\', '/'), 'configs': {}}
    if not d.exists():
        desc['missing'] = True
        return desc

    for name in _MODEL_CONFIG_FILES:
        f = d / name
        if f.is_file():
            desc['configs'][name] = _sha256_file(f)

    weights = sorted(p for p in d.glob('*.bin')) + sorted(p for p in d.glob('*.safetensors'))
    if weights:
        w = weights[0]
        st = w.stat()
        desc['weights'] = {
            'file': w.name,
            'size': st.st_size,
            'mtime_ns': st.st_mtime_ns,
        }
    else:
        desc['weights'] = None
    return desc


def fingerprint(texts: List[str], *,
                model_id: str,
                normalize: bool,
                prefix: str = '',
                extra: Optional[Dict[str, Any]] = None) -> str:
    """算缓存指纹。

    @param texts      实际传给 `model.encode()` 的字符串（**不是** chunk 正文）
    @param model_id   模型身份，用 `model_descriptor()` 的结果序列化
    @param normalize  是否 `normalize_embeddings`
    @param prefix     `'query'` / `'document'` —— 前缀不同向量就不同，必须区分
    @param extra      其他影响向量的设置（如 batch 无关，但维度、池化方式有关）
    """
    h = hashlib.sha256()
    header = {
        'format': CACHE_FORMAT,
        'model_id': model_id,
        'normalize': bool(normalize),
        'prefix': prefix,
        'extra': extra or {},
        'count': len(texts),
    }
    h.update(json.dumps(header, sort_keys=True, ensure_ascii=False).encode('utf-8'))
    h.update(b'\x1e')
    for t in texts:
        b = t.encode('utf-8')
        h.update(len(b).to_bytes(8, 'big'))
        h.update(b)
    return h.hexdigest()


@dataclass
class CacheLookup:
    """缓存查找结果。`hit=False` 时 `reason` 说明为什么没命中。"""
    hit: bool
    vec: Any = None
    reason: str = ''
    detail: Dict[str, Any] = None

    def __post_init__(self) -> None:
        if self.detail is None:
            self.detail = {}


def load(cache_path: str | Path, expected_fp: str, *, expected_rows: int) -> CacheLookup:
    """读缓存。**任何不一致都算未命中**，不猜、不修补。"""
    import numpy as np

    p = Path(cache_path)
    if not p.exists():
        return CacheLookup(False, reason='cache_missing')

    try:
        d = np.load(p, allow_pickle=False)
    except Exception as exc:  # 半截文件 / 损坏
        return CacheLookup(False, reason='read_error', detail={'error': str(exc)})

    keys = set(d.keys())
    # 旧格式没有 format 标记（ingest_vecs 只有 vec+fp，chunk_vecs 只有 vec）
    if 'format' not in keys:
        return CacheLookup(False, reason='format_mismatch',
                           detail={'found_keys': sorted(keys), 'expected': CACHE_FORMAT})
    fmt = str(d['format'])
    if fmt != CACHE_FORMAT:
        return CacheLookup(False, reason='format_mismatch',
                           detail={'found': fmt, 'expected': CACHE_FORMAT})

    if 'fp' not in keys or str(d['fp']) != expected_fp:
        return CacheLookup(False, reason='fingerprint_mismatch',
                           detail={'cached': str(d['fp']) if 'fp' in keys else None,
                                   'expected': expected_fp})

    vec = d['vec']
    if vec.shape[0] != expected_rows:
        return CacheLookup(False, reason='shape_mismatch',
                           detail={'cached_rows': int(vec.shape[0]),
                                   'expected_rows': expected_rows})
    return CacheLookup(True, vec=vec, reason='hit',
                       detail={'rows': int(vec.shape[0]), 'dim': int(vec.shape[1])})


def save(cache_path: str | Path, vec: Any, fp: str, *,
         meta: Optional[Dict[str, Any]] = None) -> Path:
    import numpy as np

    p = Path(cache_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(
        p,
        vec=vec,
        fp=fp,
        format=CACHE_FORMAT,
        meta=json.dumps(meta or {}, ensure_ascii=False, sort_keys=True),
    )
    return p


def load_or_encode(cache_path: Optional[str | Path],
                   texts: List[str],
                   encode: Callable[[List[str]], Any], *,
                   model_id: str,
                   normalize: bool = True,
                   prefix: str = 'document',
                   extra: Optional[Dict[str, Any]] = None,
                   expected_rows: Optional[int] = None) -> tuple:
    """有缓存且指纹一致就复用，否则重新编码并写回。

    返回 `(vec, info)`；`info['hit']` / `info['reason']` 用于日志和验收。
    **不吞掉"未命中"** —— 调用方能看到每次到底复用了没有、为什么没复用。
    """
    rows = len(texts) if expected_rows is None else expected_rows
    fp = fingerprint(texts, model_id=model_id, normalize=normalize,
                     prefix=prefix, extra=extra)

    got: Optional[CacheLookup] = None
    if cache_path:
        got = load(cache_path, fp, expected_rows=rows)
        if got.hit:
            return got.vec, {'hit': True, 'reason': 'hit', 'fingerprint': fp,
                             'detail': got.detail}

    vec = encode(texts)
    info = {
        'hit': False,
        'reason': got.reason if got else 'cache_disabled',
        'fingerprint': fp,
        'detail': got.detail if got else {},
    }
    if cache_path:
        save(cache_path, vec, fp, meta={'model_id': model_id, 'prefix': prefix,
                                        'normalize': bool(normalize),
                                        'rows': rows})
        info['written'] = str(cache_path)
    return vec, info
