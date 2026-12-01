# -*- coding: utf-8 -*-
"""正式库逐表内容摘要（证明"隔离验证期间正式数据零改动"）。

第一版的两个错误（2026-11-01 修）
--------------------------------
1. **`NULL` 和空字符串都序列化成 `''`** —— 把某个字段从 NULL 改成 ''，摘要相同。
   这不是"近似"，是**漏判**。
2. **字节数按字符数统计** —— 「中文」报 2 字节，实际 UTF-8 是 6 字节。
   字节数用来发现"长度变了但行数没变"，算错就失去意义。

修法
----
- **带类型前缀的序列化**：`N` / `I:123` / `F:1.5` / `S:文本` / `X:hex` / `B:1`，
  四种类型互不混淆，`NULL` 与 `''` 不再等价。
- **按实际编码统计字节**：`len(encoded_bytes)`，不是 `len(str)`。
- **同一读事务**：`BEGIN` 之后读所有表，保证是同一时刻的快照。
- **任一表失败即整体不完整**：`complete: false` + 退出码 2，
  不能"读挂了照样报一致"。

用法
----
    python scripts/db_content_fingerprint.py --db <path> --out <json>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, Optional


def encode_value(v: Any) -> bytes:
    """带类型标记的规范化编码。**不同值必须产生不同字节串。**"""
    if v is None:
        return b'N'
    if isinstance(v, bool):                      # bool 是 int 子类，先判
        return b'B:1' if v else b'B:0'
    if isinstance(v, int):
        return b'I:' + str(v).encode('utf-8')
    if isinstance(v, float):
        return b'F:' + repr(v).encode('utf-8')   # repr 保证 1.0 != 1
    if isinstance(v, str):
        return b'S:' + v.encode('utf-8')         # 空串是 b'S:'，与 NULL 的 b'N' 不同
    if isinstance(v, (bytes, bytearray, memoryview)):
        return b'X:' + bytes(v).hex().encode('ascii')
    return b'?:' + type(v).__name__.encode('utf-8') + b':' + str(v).encode('utf-8')


def table_digest(conn: sqlite3.Connection, table: str) -> Dict[str, Any]:
    cur = conn.cursor()
    cols = [r[1] for r in cur.execute(f'PRAGMA table_info("{table}")')]
    cols_sorted = sorted(cols)
    h = hashlib.sha256()
    rows = 0
    total_bytes = 0
    for row in cur.execute(f'SELECT * FROM "{table}" ORDER BY rowid'):
        rec = dict(zip(cols, row))
        parts = []
        for c in cols_sorted:
            enc = encode_value(rec.get(c))
            total_bytes += len(enc)
            parts.append(c.encode('utf-8') + b'=' + enc)
        blob = b'\x1e'.join(parts) + b'\n'
        h.update(blob)
        rows += 1
    return {'rows': rows, 'content_sha256': h.hexdigest(),
            'bytes': total_bytes, 'columns': len(cols)}


def main() -> int:
    ap = argparse.ArgumentParser(description='逐表内容摘要（只读、单事务）')
    ap.add_argument('--db', required=True)
    ap.add_argument('--out', required=True)
    args = ap.parse_args()

    conn = sqlite3.connect(f'file:{args.db}?mode=ro', uri=True)
    out: Dict[str, Any] = {'db': args.db, 'algorithm': 'typed-v2',
                           'complete': True, 'errors': [], 'tables': {}}
    try:
        # 单事务：所有表在**同一快照**上读，避免"读到一半有人写了"
        conn.execute('BEGIN')
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        for t in tables:
            try:
                out['tables'][t] = table_digest(conn, t)
            except Exception as e:
                # 任一表失败 → 整体不完整，不能报"一致"
                out['complete'] = False
                out['errors'].append(f'{t}: {type(e).__name__}: {e}')
                out['tables'][t] = {'error': f'{type(e).__name__}: {e}'}
        conn.execute('COMMIT')
    except Exception as e:
        out['complete'] = False
        out['errors'].append(f'事务失败: {type(e).__name__}: {e}')
    finally:
        conn.close()

    out['total_rows'] = sum(v.get('rows', 0) for v in out['tables'].values()
                            if 'rows' in v)
    out['total_bytes'] = sum(v.get('bytes', 0) for v in out['tables'].values()
                             if 'bytes' in v)
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2),
                              encoding='utf-8')

    flag = '完整' if out['complete'] else f'**不完整**（{len(out["errors"])} 处错误）'
    print(f'{len(out["tables"])} 张表 / {out["total_rows"]} 行 / '
          f'{out["total_bytes"]} 字节 / {flag} → {args.out}')
    return 0 if out['complete'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
