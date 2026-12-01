#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""docs/172 的命令入口，现在委托给配置驱动的 build_chart.py（docs/176）。

保留这个文件是为了让文档里的命令继续可用：

    python ai_service/scripts/build_minimal_chart.py --csv ... --out ...

等价于：

    python ai_service/scripts/build_chart.py --spec chart-tfda-fiber-veg-6 --csv ... --out ...

**新图表请直接用 build_chart.py + 规格文件**，不要再往这里加逻辑。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from build_chart import build  # noqa: E402
from services.chart_spec import load_spec  # noqa: E402

DEFAULT_SPEC = "chart-tfda-fiber-veg-6"


def main() -> int:
    parser = argparse.ArgumentParser(description="（兼容入口）核对 6 条 TFDA 记录并出图")
    parser.add_argument("--csv", default=None)
    parser.add_argument("--out", default=None)
    parser.add_argument("--spec", default=DEFAULT_SPEC)
    args = parser.parse_args()

    spec = load_spec(args.spec)
    csv_path = Path(args.csv or spec["sourceFile"])
    out_dir = Path(args.out or spec["outDir"])
    result = build(spec, csv_path, out_dir)
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
