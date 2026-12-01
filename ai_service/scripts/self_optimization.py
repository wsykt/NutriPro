"""受控自优化 CLI 包装，供人工/演练直接调用。

用法示例::

    python scripts/self_optimization.py verify-eval
    python scripts/self_optimization.py stats
"""

from __future__ import annotations

import sys
from pathlib import Path

AI_SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(AI_SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(AI_SERVICE_ROOT))

from optimization.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
