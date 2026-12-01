# -*- coding: utf-8 -*-
"""向量缓存指纹（缓存有效性修复）。

为什么这组用例必须存在
----------------------
旧实现有两处缓存，各自漏了不同的东西：

    ingest_kb_v5.py   sha1(join(chunk.id))        → 正文改了、id 没改照样命中
    eval_semantic.py  vec.shape[0] == len(chunks) → 条数一样就用旧向量

后果是**提取/切分优化被旧向量抵消**：改了正文，跑评测还是旧结果，
于是误判"改动没效果"。这组用例就是钉住"正文一变必须重新编码"。

用假编码器，不加载真模型
------------------------
`encode` 是注入的，测试里传一个计数 + 按文本内容生成向量的假函数。
这样能在 0.1 秒内证明"有没有重新编码"，而不是等 bge 跑 6 分钟。
"""

import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from kb_forge.vector_cache import (  # noqa: E402
    CACHE_FORMAT,
    fingerprint,
    load,
    load_or_encode,
    model_descriptor,
    save,
)

MODEL = 'bge-base-zh-v1.5|cfg=abc|w=100:200'


class FakeEncoder:
    """记录调用次数，按文本生成可区分的向量。"""

    def __init__(self, dim: int = 4):
        self.calls = 0
        self.batches = []
        self.dim = dim

    def __call__(self, texts):
        self.calls += 1
        self.batches.append(list(texts))
        return np.array([[float(len(t) % 97), float(i), 1.0, 0.0]
                         for i, t in enumerate(texts)], dtype='float32')[:, :self.dim]


# ---------------------------------------------------------------- 指纹本身

class TestFingerprint:
    def test_text_change_changes_fp(self):
        """条数一样、只改一个字，指纹必须变。这是旧实现最大的漏洞。"""
        a = fingerprint(['谷薯类 250~400', '蔬菜类 300~500'], model_id=MODEL, normalize=True)
        b = fingerprint(['谷薯类 250~401', '蔬菜类 300~500'], model_id=MODEL, normalize=True)
        assert a != b

    def test_order_sensitive(self):
        a = fingerprint(['甲', '乙'], model_id=MODEL, normalize=True)
        b = fingerprint(['乙', '甲'], model_id=MODEL, normalize=True)
        assert a != b

    def test_length_prefix_disambiguates(self):
        """朴素拼接有歧义：['ab','c'] 和 ['a','bc'] 拼出来都是 'abc'。"""
        a = fingerprint(['ab', 'c'], model_id=MODEL, normalize=True)
        b = fingerprint(['a', 'bc'], model_id=MODEL, normalize=True)
        assert a != b

    def test_model_change_changes_fp(self):
        a = fingerprint(['x'], model_id='m1', normalize=True)
        b = fingerprint(['x'], model_id='m2', normalize=True)
        assert a != b

    def test_normalize_flag_changes_fp(self):
        a = fingerprint(['x'], model_id=MODEL, normalize=True)
        b = fingerprint(['x'], model_id=MODEL, normalize=False)
        assert a != b

    def test_prefix_changes_fp(self):
        """查询和文档编码方式不同（BGE 非对称），不能共用一份缓存。"""
        a = fingerprint(['x'], model_id=MODEL, normalize=True, prefix='document')
        b = fingerprint(['x'], model_id=MODEL, normalize=True, prefix='query')
        assert a != b

    def test_extra_changes_fp(self):
        a = fingerprint(['x'], model_id=MODEL, normalize=True, extra={'purpose': 'ingest'})
        b = fingerprint(['x'], model_id=MODEL, normalize=True, extra={'purpose': 'eval'})
        assert a != b

    def test_stable_across_calls(self):
        args = dict(model_id=MODEL, normalize=True)
        assert fingerprint(['甲', '乙'], **args) == fingerprint(['甲', '乙'], **args)


# ---------------------------------------------------------------- 读缓存

class TestLoad:
    def test_missing(self, tmp_path):
        r = load(tmp_path / 'nope.npz', 'fp', expected_rows=2)
        assert r.hit is False and r.reason == 'cache_missing'

    def test_old_format_rejected(self, tmp_path):
        """旧 ingest_vecs.npz 只有 vec+fp，没有 format 标记 → 必须当未命中。

        这是最关键的兼容行为：升级后第一次跑要重新编码，
        而不是继续用旧方案算出来的向量。
        """
        p = tmp_path / 'old.npz'
        np.savez_compressed(p, vec=np.zeros((2, 4), dtype='float32'), fp='whatever')
        r = load(p, 'whatever', expected_rows=2)
        assert r.hit is False
        assert r.reason == 'format_mismatch'
        assert r.detail['found_keys'] == ['fp', 'vec']

    def test_format_version_mismatch(self, tmp_path):
        p = tmp_path / 'v1.npz'
        np.savez_compressed(p, vec=np.zeros((2, 4), dtype='float32'),
                            fp='f', format='vec-cache-v1')
        r = load(p, 'f', expected_rows=2)
        assert r.hit is False and r.reason == 'format_mismatch'

    def test_fingerprint_mismatch(self, tmp_path):
        p = tmp_path / 'f.npz'
        vec = np.zeros((2, 4), dtype='float32')
        save(p, vec, 'fp-A')
        r = load(p, 'fp-B', expected_rows=2)
        assert r.hit is False
        assert r.reason == 'fingerprint_mismatch'
        assert r.detail['cached'] == 'fp-A'

    def test_shape_mismatch(self, tmp_path):
        p = tmp_path / 's.npz'
        save(p, np.zeros((2, 4), dtype='float32'), 'fp-A')
        r = load(p, 'fp-A', expected_rows=3)
        assert r.hit is False and r.reason == 'shape_mismatch'

    def test_corrupt_file(self, tmp_path):
        p = tmp_path / 'bad.npz'
        p.write_bytes(b'not a real npz')
        r = load(p, 'fp', expected_rows=1)
        assert r.hit is False and r.reason == 'read_error'

    def test_hit(self, tmp_path):
        p = tmp_path / 'ok.npz'
        save(p, np.ones((3, 4), dtype='float32'), 'fp-A')
        r = load(p, 'fp-A', expected_rows=3)
        assert r.hit is True
        assert r.detail == {'rows': 3, 'dim': 4}


# ---------------------------------------------------------------- 组合行为

class TestLoadOrEncode:
    def test_reuses_when_identical(self, tmp_path):
        cache = tmp_path / 'c.npz'
        enc = FakeEncoder()
        texts = ['甲 内容', '乙 内容']
        v1, i1 = load_or_encode(cache, texts, enc, model_id=MODEL)
        assert i1['hit'] is False and enc.calls == 1
        v2, i2 = load_or_encode(cache, texts, enc, model_id=MODEL)
        assert i2['hit'] is True and enc.calls == 1, "第二次不该再编码"
        assert np.array_equal(v1, v2)

    def test_reencodes_when_text_changes_same_count(self, tmp_path):
        """**核心验收**：条数不变、只有正文变 → 必须重新编码。

        旧实现（id 哈希 / 条数比较）在这个场景下会命中旧缓存。
        """
        cache = tmp_path / 'c.npz'
        enc = FakeEncoder()
        load_or_encode(cache, ['甲 250~400', '乙 300~500'], enc, model_id=MODEL)
        assert enc.calls == 1

        _v, info = load_or_encode(cache, ['甲 250~401', '乙 300~500'], enc, model_id=MODEL)
        assert info['hit'] is False
        assert info['reason'] == 'fingerprint_mismatch'
        assert enc.calls == 2, "正文变了必须重新编码"

    def test_reencodes_when_model_changes(self, tmp_path):
        cache = tmp_path / 'c.npz'
        enc = FakeEncoder()
        texts = ['甲']
        load_or_encode(cache, texts, enc, model_id='m1')
        _v, info = load_or_encode(cache, texts, enc, model_id='m2')
        assert info['hit'] is False and enc.calls == 2

    def test_reencodes_when_prefix_changes(self, tmp_path):
        cache = tmp_path / 'c.npz'
        enc = FakeEncoder()
        texts = ['甲']
        load_or_encode(cache, texts, enc, model_id=MODEL, prefix='document')
        _v, info = load_or_encode(cache, texts, enc, model_id=MODEL, prefix='query')
        assert info['hit'] is False and enc.calls == 2

    def test_reencodes_when_count_changes(self, tmp_path):
        cache = tmp_path / 'c.npz'
        enc = FakeEncoder()
        load_or_encode(cache, ['甲'], enc, model_id=MODEL)
        _v, info = load_or_encode(cache, ['甲', '乙'], enc, model_id=MODEL)
        assert info['hit'] is False and enc.calls == 2

    def test_reencodes_on_old_cache_file(self, tmp_path):
        """旧格式缓存文件摆在原地，第一次跑必须重编码。"""
        cache = tmp_path / 'ingest_vecs.npz'
        np.savez_compressed(cache, vec=np.zeros((2, 4), dtype='float32'), fp='old')
        enc = FakeEncoder()
        _v, info = load_or_encode(cache, ['甲', '乙'], enc, model_id=MODEL)
        assert info['hit'] is False
        assert info['reason'] == 'format_mismatch'
        assert enc.calls == 1

    def test_no_cache_path_always_encodes(self):
        enc = FakeEncoder()
        _v, info = load_or_encode(None, ['甲'], enc, model_id=MODEL)
        assert info['hit'] is False and info['reason'] == 'cache_disabled'
        assert enc.calls == 1

    def test_written_file_has_metadata(self, tmp_path):
        import json

        cache = tmp_path / 'c.npz'
        load_or_encode(cache, ['甲'], FakeEncoder(), model_id=MODEL, prefix='document')
        d = np.load(cache, allow_pickle=False)
        assert str(d['format']) == CACHE_FORMAT
        meta = json.loads(str(d['meta']))
        assert meta['prefix'] == 'document'
        assert meta['normalize'] is True
        assert meta['rows'] == 1
        assert meta['model_id'] == MODEL


# ---------------------------------------------------------------- 模型身份

class TestModelDescriptor:
    def test_missing_dir(self, tmp_path):
        d = model_descriptor(tmp_path / 'nope')
        assert d['missing'] is True

    def test_tracks_weight_size(self, tmp_path):
        """同路径换了权重文件，描述必须变（缓存要失效）。"""
        m = tmp_path / 'model'
        m.mkdir()
        (m / 'config.json').write_text('{"hidden_size": 768}')
        w = m / 'pytorch_model.bin'
        w.write_bytes(b'x' * 100)
        d1 = model_descriptor(m)

        w.write_bytes(b'x' * 200)
        d2 = model_descriptor(m)
        assert d1['weights']['size'] != d2['weights']['size']

    def test_tracks_config_content(self, tmp_path):
        m = tmp_path / 'model'
        m.mkdir()
        cfg = m / 'config.json'
        cfg.write_text('{"hidden_size": 768}')
        (m / 'pytorch_model.bin').write_bytes(b'x' * 10)
        a = model_descriptor(m)
        cfg.write_text('{"hidden_size": 1024}')
        b = model_descriptor(m)
        assert a['configs']['config.json'] != b['configs']['config.json']

    def test_stable_path_format(self, tmp_path):
        m = tmp_path / 'model'
        m.mkdir()
        d = model_descriptor(m)
        assert '\\' not in d['model_dir'], "路径要统一成正斜杠，否则跨平台指纹不稳"


# ---------------------------------------------------------------- 与真实切分对齐

class TestRealChunkShape:
    """用真实 `build()` 切出来的 chunk 验证：改一个字，指纹就变。

    不依赖外部迁移包 —— 在临时目录写两篇 md 走真实切分路径，
    所以这组用例在任何机器上都能跑（不会因为目录不存在而 skip）。
    """

    @pytest.fixture(scope='class')
    def md_dir(self, tmp_path_factory):
        d = tmp_path_factory.mktemp('kbmd')
        (d / '01_基础标准').mkdir()
        (d / '01_基础标准' / '术语表.md').write_text(
            '# 术语表\n\n'
            '- **优质蛋白**：蛋白质质量评价中的高质量蛋白。\n'
            '- **膳食纤维**：不被人体消化吸收的多糖。\n'
            '- ** glycemic index**：血糖生成指数。\n',
            encoding='utf-8')
        (d / '01_基础标准' / '指南.md').write_text(
            '# 指南\n\n'
            '## 准则三\n\n'
            '谷薯类每天 250~400 g。\n\n'
            '## 准则四\n\n'
            '蔬菜每天 300~500 g。\n',
            encoding='utf-8')
        return d

    def test_chunks_are_real(self, md_dir):
        from scripts.build_kb_chunks import build

        chunks = build(str(md_dir), None)
        assert len(chunks) >= 3, f"切分没产出预期 chunk：{[c.id for c in chunks]}"

    def test_ingest_texts_are_what_get_hashed(self, md_dir):
        """指纹算的是 `anchor + 正文`，不是 id。"""
        from scripts.build_kb_chunks import build

        chunks = build(str(md_dir), None)
        texts = [f'{c.anchor} {c.text}' for c in chunks]
        ids = [c.id for c in chunks]

        fp_text = fingerprint(texts, model_id=MODEL, normalize=True)
        fp_ids = fingerprint(ids, model_id=MODEL, normalize=True)
        assert fp_text != fp_ids, "按 id 和按文本算出的指纹不该相同"

        texts2 = list(texts)
        texts2[0] = texts2[0] + '（改）'
        assert fingerprint(texts2, model_id=MODEL, normalize=True) != fp_text

    def test_body_edit_with_same_ids_changes_fp(self, md_dir):
        """**核心验收（真实切分）**：改 md 正文一个字、chunk id 全不变 → 指纹必须变。

        这正是旧实现的漏洞场景：id 哈希看不出来。
        """
        import shutil

        from scripts.build_kb_chunks import build

        before = build(str(md_dir), None)
        fp_before = fingerprint([f'{c.anchor} {c.text}' for c in before],
                                model_id=MODEL, normalize=True)

        # 复制一份，只改一个数字（250~400 → 250~401）
        d2 = md_dir.parent / 'kbmd_edited'
        if d2.exists():
            shutil.rmtree(d2)
        shutil.copytree(md_dir, d2)
        f = d2 / '01_基础标准' / '指南.md'
        f.write_text(f.read_text(encoding='utf-8').replace('250~400', '250~401'),
                     encoding='utf-8')

        after = build(str(d2), None)
        fp_after = fingerprint([f'{c.anchor} {c.text}' for c in after],
                               model_id=MODEL, normalize=True)

        assert [c.id for c in before] == [c.id for c in after], \
            "这个场景的前提是 id 完全不变"
        assert fp_before != fp_after, "正文改了但指纹没变 —— 缓存会复用旧向量"

        shutil.rmtree(d2, ignore_errors=True)
