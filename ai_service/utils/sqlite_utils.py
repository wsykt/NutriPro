"""SQLite 连接统一封装（稳定性优化）

为项目内全部 SQLite 库统一提供：
- WAL 日志模式（读写并发，避免 database is locked）
- busy_timeout（写锁冲突时等待而非直接抛异常）
- 统一错误处理
- **只读模式**（readonly=True）：跨进程读别人拥有写权的库时强制无写副作用

用法：
    from utils.sqlite_utils import get_conn
    conn = get_conn(db_path)
    try:
        ...
    finally:
        conn.close()

    # 只读（例如 AI 服务读 Java 的 health.db）：
    conn = get_conn(db_path, readonly=True)
"""
import sqlite3
import os
import urllib.parse
from typing import Optional


DEFAULT_BUSY_TIMEOUT_MS = 5000


def _resolve_busy_timeout(busy_timeout_ms: Optional[int]) -> int:
    """允许按库/按部署覆盖忙等时长。

    全局默认保持 5s 不变；多 worker 共享的高写入库可通过
    ``SQLITE_BUSY_TIMEOUT_MS`` 或显式参数调大。
    """
    if busy_timeout_ms is not None:
        return max(0, int(busy_timeout_ms))
    raw = os.getenv("SQLITE_BUSY_TIMEOUT_MS")
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            pass
    return DEFAULT_BUSY_TIMEOUT_MS


def get_conn(db_path: str, busy_timeout_ms: Optional[int] = None,
             readonly: bool = False) -> sqlite3.Connection:
    """创建带 WAL + busy_timeout 的 SQLite 连接。

    Args:
        db_path: 数据库文件路径。
        busy_timeout_ms: 写锁冲突最长等待；None 时取 ``SQLITE_BUSY_TIMEOUT_MS``，
            再退回 5000ms。
        readonly: True 时以 ``file:...?mode=ro`` URI 打开，**任何写操作（含 DDL /
            PRAGMA journal_mode）都会被 SQLite 拒绝**。

    readonly 的使用场景：AI 服务统计接口需要读 ``backend-health/data/health.db``，
    但该库的写权属于 Java 后端（唯一写入方，带审核与审计）。以可写方式打开，
    任何一次误写/误迁移都会绕过 Java 直接污染业务库，且不留下审计记录。
    只读模式下**文件不存在会直接报错而不是静默新建空库**，也能防住
    "路径写错 → 得到一个空库 → 统计全是 0" 的假象。
    """
    timeout = _resolve_busy_timeout(busy_timeout_ms)
    if readonly:
        # Windows 路径需转成 file URI；safe 保留 / 与 :，其余（空格/中文/#/?）转义
        abs_path = os.path.abspath(db_path).replace("\\", "/")
        uri = "file:" + urllib.parse.quote(abs_path, safe="/:") + "?mode=ro"
        # 不建目录：只读连接的语义就是"文件必须已存在"
        conn = sqlite3.connect(uri, uri=True)
        # 只读连接不得执行 PRAGMA journal_mode（那是写操作，会直接报错）
        conn.execute(f"PRAGMA busy_timeout={timeout}")
        return conn

    if db_path and os.path.dirname(db_path):
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL")
    # 写锁冲突时最多等待 timeout 毫秒，避免并发写入直接抛 database is locked
    conn.execute(f"PRAGMA busy_timeout={timeout}")
    return conn



def init_db(db_path: str, ddl_statements: list, indexes: Optional[list] = None):
    """初始化数据库：建表 + 建索引（幂等）"""
    conn = get_conn(db_path)
    try:
        cur = conn.cursor()
        for ddl in ddl_statements:
            cur.execute(ddl)
        for idx in (indexes or []):
            try:
                cur.execute(idx)
            except sqlite3.OperationalError:
                pass  # 索引已存在
        conn.commit()
    finally:
        conn.close()
