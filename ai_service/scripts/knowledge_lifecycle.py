"""知识启用/撤回命令行。

示例::

    # 撤回一条知识（按集合 + 文档 id）
    python scripts/knowledge_lifecycle.py retract \
        --collection kb_guide --document-id health_1 \
        --actor zhangsan --reason "来源被期刊撤稿" --articles-root test_results/v32_pipeline

    # 撤回一个来源下的全部知识
    python scripts/knowledge_lifecycle.py retract \
        --source "食物GI值表" --actor zhangsan --reason "GI 表无法溯源"

    # 恢复
    python scripts/knowledge_lifecycle.py reinstate \
        --collection kb_guide --document-id health_1 \
        --actor lisi --reason "已补充一手出处"

    # 查看当前撤回项 / 只看影响面
    python scripts/knowledge_lifecycle.py list
    python scripts/knowledge_lifecycle.py impact --source "食物GI值表"
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.knowledge_lifecycle import (  # noqa: E402
    active_retractions,
    append_event,
    scan_article_impact,
)


def _target(args) -> dict:
    target = {
        "collection": args.collection or "",
        "document_id": args.document_id or "",
        "source": args.source or "",
        "chunk_id": args.chunk_id or "",
    }
    return {k: v for k, v in target.items() if v}


def _roots(args):
    if not args.articles_root:
        return None
    return [Path(p) for p in args.articles_root]


def _cmd_retract(args) -> int:
    target = _target(args)
    impact = scan_article_impact([target], roots=_roots(args))
    payload = {
        "action": "retract",
        "target": target,
        "actor": args.actor,
        "reason": args.reason,
        "impact": {
            "scanned_roots": args.articles_root or [str(ROOT / "test_results" / "v32_pipeline")],
            "article_count": len(impact),
            "articles": impact,
            "handling": "撤回只影响后续检索；旧文章标记为待复审，不自动改写正文。",
        },
    }
    if args.dry_run:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    event = append_event(
        action="retract",
        target=target,
        actor=args.actor,
        reason=args.reason,
        impact=payload["impact"],
        path=args.ledger,
    )
    print(json.dumps(event, ensure_ascii=False, indent=2))
    return 0


def _cmd_reinstate(args) -> int:
    if args.dry_run:
        print(json.dumps({"action": "reinstate", "target": _target(args),
                          "actor": args.actor, "reason": args.reason},
                         ensure_ascii=False, indent=2))
        return 0
    event = append_event(
        action="reinstate",
        target=_target(args),
        actor=args.actor,
        reason=args.reason,
        path=args.ledger,
    )
    print(json.dumps(event, ensure_ascii=False, indent=2))
    return 0


def _cmd_list(args) -> int:
    events = active_retractions(args.ledger)
    print(json.dumps(events, ensure_ascii=False, indent=2))
    return 0


def _cmd_impact(args) -> int:
    target = _target(args)
    impact = scan_article_impact([target], roots=_roots(args))
    print(json.dumps(
        {
            "target": target,
            "article_count": len(impact),
            "articles": impact,
            "handling": "旧文章不自动改写；由内容负责人复审后决定更新引用或撤稿。",
        },
        ensure_ascii=False,
        indent=2,
    ))
    return 0


def _add_target_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--collection", help="集合名，如 kb_guide")
    parser.add_argument("--document-id", help="Chroma 文档 id")
    parser.add_argument("--source", help="来源名（精确匹配，或分号拆分后的单个来源）")
    parser.add_argument("--chunk-id", help="chunk_id 元数据")
    parser.add_argument("--ledger", help="台账路径，默认 data/knowledge_lifecycle.jsonl")
    parser.add_argument("--actor", help="操作人（撤回/恢复必填）")
    parser.add_argument("--reason", help="原因（撤回/恢复必填）")
    parser.add_argument("--articles-root", action="append",
                        help="旧文章 checkpoint 根目录，可重复")
    parser.add_argument("--dry-run", action="store_true", help="只打印，不写台账")


def main() -> int:
    parser = argparse.ArgumentParser(description="知识启用/撤回与影响面查询")
    sub = parser.add_subparsers(dest="command", required=True)

    p_retract = sub.add_parser("retract", help="撤回知识")
    _add_target_args(p_retract)
    p_retract.set_defaults(func=_cmd_retract)

    p_reinstate = sub.add_parser("reinstate", help="恢复知识")
    _add_target_args(p_reinstate)
    p_reinstate.set_defaults(func=_cmd_reinstate)

    p_list = sub.add_parser("list", help="列出当前撤回项")
    p_list.add_argument("--ledger", help="台账路径")
    p_list.set_defaults(func=_cmd_list)

    p_impact = sub.add_parser("impact", help="查询旧文章影响面（不写台账）")
    _add_target_args(p_impact)
    p_impact.set_defaults(func=_cmd_impact)

    args = parser.parse_args()
    if args.command in {"retract", "reinstate"}:
        if not args.actor or not args.reason:
            parser.error("retract/reinstate 必须提供 --actor 和 --reason")
        try:
            _target(args)
        except ValueError as exc:
            parser.error(str(exc))
    if args.command in {"impact", "retract"}:
        try:
            _target(args)
        except ValueError as exc:
            parser.error(str(exc))
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
