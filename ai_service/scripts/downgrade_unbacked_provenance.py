# -*- coding: utf-8 -*-
"""把“本地没有原件”的语料来源声明统一降为转述（不可对外引用）。

背景（2026-11-15 事实核查）
--------------------------------------------------------------------------
三类语料在本地都**没有原件**：

1. ``kb_food_cfcd_*`` 1539 条食物卡：数值来自第三方 OCR 仓库
   ``github.com/Sanotsu/china-food-composition-data``，无页码/表号；
2. ``kb_food`` 其余 22 条（8 条 GI 表 + 14 条指南/成分表要点）：种子文本，
   同样无页码/表号；
3. ``kb_lit_net_*`` 29 张循证卡：只有“期刊+卷期页”的题录，**没有 PMID/DOI**，
   本地也没有对应原文 PDF。

所以统一声明为：

    provenance_type          = secondary_transcription   （解析为 C_secondary）
    public_citation_eligible = false                     （不可对外引用）
    verification_status      = unverifiable              （原件未核，策略层 fail-closed）
    provenance_evidence      = 该类的具体证据说明

写入纪律
--------------------------------------------------------------------------
* 源快照只读，产物写到**新的**注册表快照（不覆盖已冻结的 registry）；
* ``--dry-run`` 默认；``--write`` 才落盘；
* 幂等：重复运行只统计 ``already_declared``，不重复改；
* 只改 ``alias.metadata_json``，不动正文、chunk、locator、审核状态、source 表。

用法：
    python scripts/downgrade_unbacked_provenance.py            # 只看差异
    python scripts/downgrade_unbacked_provenance.py --write    # 写到新快照
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

AI_ROOT = Path(__file__).resolve().parents[1]
if str(AI_ROOT) not in sys.path:
    sys.path.insert(0, str(AI_ROOT))

from scripts.eval_rag_trust import corpus_digest, load_live_rows  # noqa: E402
from services.knowledge_policy import resolve_record  # noqa: E402

DEFAULT_SOURCE = AI_ROOT / "test_results" / "kb_locator_backfill_20261114" / "registry.sqlite3"
DEFAULT_OUT = AI_ROOT / "test_results" / "kb_food_provenance_downgrade_20261115"

EVIDENCE_CFCD = (
    "original_not_in_hand; values from github Sanotsu/china-food-composition-data "
    "(OCR of 6th ed., no page/table anchor)"
)
EVIDENCE_SEED = (
    "original_not_in_hand; editorial seed card (GI / guideline digest), "
    "no page/table anchor"
)
EVIDENCE_LIT = (
    "no_pmid_doi_and_no_local_original; journal citations only, "
    "values transcribed from secondary sources"
)


def declaration(evidence: str) -> dict:
    return {
        "provenance_type": "secondary_transcription",
        "public_citation_eligible": False,
        "verification_status": "unverifiable",
        "provenance_evidence": evidence,
    }


GROUPS = [
    {
        "name": "cfcd_food_cards",
        "collection": "kb_food",
        "match": lambda doc_id: doc_id.startswith("kb_food_cfcd_"),
        "evidence": EVIDENCE_CFCD,
    },
    {
        "name": "seed_food_cards",
        "collection": "kb_food",
        "match": lambda doc_id: not doc_id.startswith("kb_food_cfcd_"),
        "evidence": EVIDENCE_SEED,
    },
    {
        "name": "literature_cards",
        "collection": "kb_literature",
        "match": lambda doc_id: doc_id.startswith("kb_lit_net_"),
        "evidence": EVIDENCE_LIT,
    },
]


def now() -> str:
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def prepare(source: Path, out_dir: Path) -> Path:
    target = out_dir / "registry.sqlite3"
    out_dir.mkdir(parents=True, exist_ok=True)
    if target.resolve() == source.resolve():
        return target
    if not target.exists():
        shutil.copy2(source, target)
    return target


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    ap.add_argument("--out-dir", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--write", action="store_true", help="落盘；缺省只做 dry-run")
    args = ap.parse_args()

    source = args.source.resolve()
    before_digest = corpus_digest(load_live_rows(source))
    registry = prepare(source, args.out_dir.resolve())

    conn = sqlite3.connect(str(registry))
    conn.row_factory = sqlite3.Row
    summary = {
        "generated_at": now(),
        "mode": "write" if args.write else "dry-run",
        "source_registry": str(source),
        "target_registry": str(registry),
        "source_corpus_sha256": before_digest,
        "source_registry_sha256": sha256_file(source),
        "groups": {},
    }

    for group in GROUPS:
        rows = conn.execute(
            "select a.document_id, a.metadata_json, s.locator "
            "from alias a left join source s on s.source_id = a.source_id "
            "where a.collection_name = ?",
            (group["collection"],),
        ).fetchall()
        decl = declaration(group["evidence"])
        changed, already, tier_pairs, usage_delta = [], 0, {}, {}
        for row in rows:
            doc_id = row["document_id"]
            if not group["match"](doc_id):
                continue
            meta = json.loads(row["metadata_json"] or "{}")
            if all(meta.get(k) == v for k, v in decl.items()):
                already += 1
                continue
            before = resolve_record(meta, collection=group["collection"], record_id=doc_id)
            after = resolve_record(dict(meta, **decl), collection=group["collection"],
                                   record_id=doc_id)
            changed.append({
                "document_id": doc_id,
                "source": str(meta.get("source") or "")[:80],
                "locator": row["locator"],
                "tier_before": before["tier"],
                "tier_after": after["tier"],
                "usages_removed": sorted(set(before["allowed_usages"]) - set(after["allowed_usages"])),
            })
            key = "%s->%s" % (before["tier"], after["tier"])
            tier_pairs[key] = tier_pairs.get(key, 0) + 1
            for usage in set(before["allowed_usages"]) - set(after["allowed_usages"]):
                usage_delta[usage] = usage_delta.get(usage, 0) + 1
            if args.write:
                conn.execute(
                    "update alias set metadata_json=? "
                    "where collection_name=? and document_id=?",
                    (json.dumps(dict(meta, **decl), ensure_ascii=False),
                     group["collection"], doc_id),
                )
        if args.write:
            conn.commit()
        summary["groups"][group["name"]] = {
            "changed": len(changed),
            "already_declared": already,
            "tier_transitions": tier_pairs,
            "usages_removed_counts": usage_delta,
            "records": changed,
        }

    conn.close()
    summary["target_corpus_sha256"] = corpus_digest(load_live_rows(registry))
    summary["target_registry_sha256"] = sha256_file(registry)

    out_dir = args.out_dir.resolve()
    total = sum(g["changed"] for g in summary["groups"].values())
    name = "downgrade_report.json" if total else "downgrade_recheck.json"
    (out_dir / name).write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                                encoding="utf-8")
    print(json.dumps({
        "mode": summary["mode"],
        "groups": {k: {kk: v[kk] for kk in ("changed", "already_declared",
                                            "tier_transitions", "usages_removed_counts")}
                   for k, v in summary["groups"].items()},
        "source_corpus_sha256": summary["source_corpus_sha256"],
        "target_corpus_sha256": summary["target_corpus_sha256"],
        "source_registry_sha256": summary["source_registry_sha256"],
        "target_registry_sha256": summary["target_registry_sha256"],
    }, ensure_ascii=False, indent=2))
    print("report:", out_dir / name)


if __name__ == "__main__":
    main()
