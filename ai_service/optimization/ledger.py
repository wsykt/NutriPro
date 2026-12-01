"""append-only 台账与哈希工具。

为什么是 append-only：自优化每一步（登记、候选、评测、预审、批准、生效、回退）
都要能回答"谁、何时、为什么"。可变的 JSON 状态会覆盖历史，无法审计，
因此除 ``state.json``（当前生效配置）外，其余记录只追加、不删除、不改写。

``state.json`` 与快照用原子写（临时文件 + os.replace）。
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA_DIR = ROOT / "data" / "self_optimization"
SCHEMA = "self-optimization-ledger-v1"


def default_data_dir() -> Path:
    return Path(os.getenv("SELF_OPT_DATA_DIR", str(DEFAULT_DATA_DIR)))


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}-{datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_json(value: Any) -> str:
    return sha256_text(canonical_json(value))


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


class Ledger:
    """按数据目录组织的 JSONL 台账 + JSON 状态文件。"""

    def __init__(self, data_dir: Optional[str | Path] = None):
        self.data_dir = Path(data_dir) if data_dir else default_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    def path(self, name: str) -> Path:
        p = self.data_dir / name
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def exists(self, name: str) -> bool:
        return self.path(name).exists()

    def append(self, name: str, record: Mapping[str, Any]) -> Dict[str, Any]:
        rec = dict(record)
        rec.setdefault("schema", SCHEMA)
        rec.setdefault("at", now_iso())
        line = json.dumps(rec, ensure_ascii=False, sort_keys=True)
        p = self.path(name)
        with open(p, "a", encoding="utf-8") as f:
            f.write(line + "\n")
            f.flush()
            os.fsync(f.fileno())
        return rec

    def read(self, name: str) -> List[Dict[str, Any]]:
        p = self.path(name)
        if not p.exists():
            return []
        records: List[Dict[str, Any]] = []
        for lineno, line in enumerate(p.read_text(encoding="utf-8").splitlines(), start=1):
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{name} 第 {lineno} 行不是合法 JSON: {exc}") from exc
            if not isinstance(item, Mapping):
                raise ValueError(f"{name} 第 {lineno} 行不是 JSON 对象")
            records.append(dict(item))
        return records

    def iter_read(self, name: str) -> Iterable[Dict[str, Any]]:
        yield from self.read(name)

    # ------------------------------------------------------------------
    def write_json(self, name: str, payload: Any) -> Path:
        p = self.path(name)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp, p)
        return p

    def read_json(self, name: str, default: Any = None) -> Any:
        p = self.path(name)
        if not p.exists():
            return default
        return json.loads(p.read_text(encoding="utf-8"))

    def file_sha256(self, name: str) -> str:
        return sha256_file(self.path(name))

    def json_sha256(self, name: str) -> str:
        return sha256_json(self.read_json(name, {}))
