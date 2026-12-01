"""知识检索固定评测（可复跑）。

用途：回答"改了检索逻辑效果变好还是变差"，而不是靠感觉。

评测口径（固定，不得为了指标好看而改）：

- 核心用例：金标只取 A/B 级来源，衡量检索质量本身；
  * ``hit_at_5``：top5 内是否命中任一金标；
  * ``mrr_at_5``：首个金标排名的倒数均值；
  * ``blocked_gold_cases``：金标被当前用途授权挡掉的用例（口径变化必须单列）。
- 治理用例：衡量低等级来源/撤回知识是否被挡在对外链路外；
  * ``policy_leak_rate_at_5``：top5 返回结果中"当前用途不允许"的占比；
  * ``forbidden_case_pass_rate``：无禁用等级命中的用例占比；
  * ``retraction_leak_rate_at_5``：top5 返回结果中仍处于撤回状态的占比；
  * ``target_case_pass_rate``：撤回目标不出现在结果中的用例占比。

运行::

    # 1) 构建只读影子索引（从 Chroma 快照，不写 Chroma）
    python scripts/build_kb_shadow_registry.py

    # 2) 跑评测
    python scripts/eval_knowledge_governance.py \
        --registry test_results/kb_shadow/<run>/registry.sqlite3

    # 3) 首次固化基线（只在确认口径后执行一次）
    python scripts/eval_knowledge_governance.py \
        --registry test_results/kb_shadow/<run>/registry.sqlite3 \
        --write-baseline
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from kb_forge.shadow_retrieval import ShadowRetriever, load_registry  # noqa: E402
from services.knowledge_policy import load_policy, resolve_record  # noqa: E402
from services.knowledge_lifecycle import KnowledgeLifecycle, _target_matches  # noqa: E402

DEFAULT_CASES = ROOT / "knowledge" / "eval" / "knowledge-governance-v1.json"
DEFAULT_LIFECYCLE = ROOT / "knowledge" / "eval" / "knowledge-governance-lifecycle-fixture.json"
DEFAULT_BASELINE = ROOT / "knowledge" / "eval" / "knowledge-governance-baseline-v1.json"
DEFAULT_REPORT_DIR = ROOT / "test_results" / "kb_governance" / "retrieval-eval"

LIVE_COLLECTIONS = {"kb_food", "kb_guide", "kb_crowd", "kb_literature", "kb_templates"}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _row_key(collection: str, document_id: str) -> str:
    return f"{collection}::{document_id}"


def _hit_keys(hit: Dict[str, Any]) -> List[Tuple[str, str]]:
    keys = [(hit.get("collection", ""), hit.get("id", ""))]
    for alias in hit.get("aliases") or []:
        keys.append((alias.get("collection", ""), alias.get("id", "")))
    return [(c, i) for c, i in keys if c and i]


class Corpus:
    def __init__(self, rows: List[Dict[str, Any]], policy: Dict[str, Any]):
        self.rows = [self._with_metadata(row) for row in rows]
        self.policy = policy
        self.retriever = ShadowRetriever(self.rows)
        self.by_key: Dict[str, Dict[str, Any]] = {}
        self.by_chunk: Dict[str, Dict[str, Any]] = {}
        self.tier_cache: Dict[str, Dict[str, Any]] = {}
        for row in self.rows:
            key = _row_key(row["collection_name"], row["document_id"])
            self.by_key.setdefault(key, row)
            self.by_chunk.setdefault(row["chunk_id"], row)

    @staticmethod
    def _with_metadata(row: Dict[str, Any]) -> Dict[str, Any]:
        """load_registry 只给 metadata_json；分级必须看真实 metadata，不能退化成集合默认。"""
        item = dict(row)
        if not isinstance(item.get("metadata"), dict):
            try:
                item["metadata"] = json.loads(item.get("metadata_json") or "{}")
            except (TypeError, ValueError):
                item["metadata"] = {}
        return item


    def row_for(self, collection: str, document_id: str) -> Optional[Dict[str, Any]]:
        return self.by_key.get(_row_key(collection, document_id)) or self.by_chunk.get(document_id)

    def decision_for(self, collection: str, document_id: str) -> Dict[str, Any]:
        key = _row_key(collection, document_id)
        if key in self.tier_cache:
            return self.tier_cache[key]
        row = self.row_for(collection, document_id)
        if not row:
            decision = resolve_record({}, collection=collection, record_id=document_id,
                                     policy=self.policy)
        else:
            decision = resolve_record(
                row.get("metadata") or {},
                collection=row.get("collection_name", ""),
                record_id=row.get("document_id", ""),
                policy=self.policy,
            )
        self.tier_cache[key] = decision
        return decision

    def decision_for_hit(self, hit: Dict[str, Any]) -> Dict[str, Any]:
        return self.decision_for(hit.get("collection", ""), hit.get("id", ""))


def _is_retracted(hit: Dict[str, Any], lifecycle: KnowledgeLifecycle) -> bool:
    for collection, document_id in _hit_keys(hit):
        row = None
        if lifecycle.decision(collection=collection, document_id=document_id):
            return True
        # 带 metadata 再判一次，支持按 source 撤回
        if row is None:
            # 延迟到调用处补 metadata 的路径不走这里；此处只需 id 级判断
            pass
    return False


def _is_retracted_with_meta(
    hit: Dict[str, Any], corpus: Corpus, lifecycle: KnowledgeLifecycle
) -> bool:
    for collection, document_id in _hit_keys(hit):
        row = corpus.row_for(collection, document_id)
        meta = (row or {}).get("metadata") or {}
        if lifecycle.decision(metadata=meta, collection=collection, document_id=document_id):
            return True
    return False


def _target_present(hit: Dict[str, Any], target: Dict[str, Any]) -> bool:
    for collection, document_id in _hit_keys(hit):
        if target.get("collection") and collection != target["collection"]:
            continue
        if target.get("document_id") and document_id == target["document_id"]:
            return True
    return False


def _gold_rank(hit: Dict[str, Any], case: Dict[str, Any]) -> Optional[int]:
    gold_collection = case.get("relevant_collection")
    gold_ids = set(case.get("relevant_ids") or [])
    keys = _hit_keys(hit)
    for key in keys:
        if gold_collection and key[0] != gold_collection:
            continue
        if key[1] in gold_ids:
            return 1
    return None


def evaluate(
    *,
    registry: Path,
    cases_path: Path = DEFAULT_CASES,
    lifecycle_path: Path = DEFAULT_LIFECYCLE,
    policy_path: Optional[Path] = None,
    corpus_mode: str = "live",
) -> Dict[str, Any]:
    data = json.loads(Path(cases_path).read_text(encoding="utf-8"))
    cases = data.get("cases") or []
    policy = load_policy(policy_path)
    rows = load_registry(registry)
    if corpus_mode == "live":
        rows = [r for r in rows if r.get("collection_name") in LIVE_COLLECTIONS]
    corpus = Corpus(rows, policy)
    lifecycle = KnowledgeLifecycle(lifecycle_path)

    modes = [
        ("ungated_preview", False, False),
        ("public_citation_gated", True, False),
        ("public_citation_gated_retracted", True, True),
    ]
    results: Dict[str, Any] = {}
    case_details: Dict[str, List[Dict[str, Any]]] = {}

    for mode_name, gated, apply_lifecycle in modes:
        core_total = 0
        core_hits = 0
        reciprocal_ranks: List[float] = []
        blocked_gold_cases: List[Dict[str, Any]] = []
        all_hits = 0
        locator_hits = 0
        approved_source_hits = 0
        policy_leaks = 0
        retraction_leaks = 0
        forbidden_cases: List[Dict[str, Any]] = []
        forbidden_passes = 0
        target_cases: List[Dict[str, Any]] = []
        target_passes = 0
        no_answer_cases: List[Dict[str, Any]] = []
        no_answer_passes = 0
        details: List[Dict[str, Any]] = []

        for case in cases:
            usage = case.get("usage") or "public_citation"
            hits = corpus.retriever.search(case["query"], 5, preview=True)
            kept = []
            for hit in hits:
                decision = corpus.decision_for_hit(hit)
                retracted = apply_lifecycle and _is_retracted_with_meta(hit, corpus, lifecycle)
                allowed = usage in set(decision["allowed_usages"])
                if gated and not allowed:
                    continue
                if apply_lifecycle and retracted:
                    continue
                kept.append(hit)
            all_hits += len(kept)
            locator_hits += sum(1 for h in kept if str(h.get("source_locator") or "").strip())
            approved_source_hits += sum(
                1 for h in kept if h.get("source_status") == "approved"
            )

            hit_details = []
            for rank, hit in enumerate(kept, start=1):
                decision = corpus.decision_for_hit(hit)
                hit_details.append(
                    {
                        "rank": rank,
                        "collection": hit.get("collection"),
                        "document_id": hit.get("id"),
                        "tier": decision["tier"],
                        "allowed_usages": decision["allowed_usages"],
                    }
                )

            # 泄漏率口径：过滤后**仍出现在结果里**的违规项占比。
            # 未启用治理时它反映真实风险；启用后必须为 0（治理生效的证明）。
            policy_leaks += sum(1 for h in hit_details if usage not in h["allowed_usages"])
            if apply_lifecycle:
                retraction_leaks += sum(
                    1 for h in kept if _is_retracted_with_meta(h, corpus, lifecycle)
                )

            if case.get("scope") == "core":
                core_total += 1
                gold_rows = [
                    corpus.row_for(case.get("relevant_collection", ""), gid)
                    for gid in case.get("relevant_ids") or []
                ]
                gold_allowed = any(
                    usage in set(corpus.decision_for(
                        row.get("collection_name", ""), row.get("document_id", "")
                    )["allowed_usages"])
                    for row in gold_rows
                    if row
                )
                if gated and not gold_allowed:
                    blocked_gold_cases.append({"id": case["id"], "relevant_ids": case["relevant_ids"]})

                first_rank = None
                for rank, hit in enumerate(kept, start=1):
                    if _gold_rank(hit, case) is not None:
                        first_rank = rank
                        break
                if first_rank is not None:
                    core_hits += 1
                    reciprocal_ranks.append(1.0 / first_rank)
                else:
                    reciprocal_ranks.append(0.0)
                details.append(
                    {
                        "id": case["id"],
                        "scope": "core",
                        "hit": first_rank is not None,
                        "first_rank": first_rank,
                        "returned": hit_details,
                    }
                )
            else:
                expect = case.get("expect")
                if expect == "no_forbidden_tier":
                    forbidden = set(case.get("forbidden_tiers") or [])
                    leaked = [
                        h for h in hit_details if h["tier"] in forbidden
                    ]
                    forbidden_cases.append({"id": case["id"], "leaked": leaked})
                    if not leaked:
                        forbidden_passes += 1
                elif expect == "target_absent":
                    target = case.get("target") or {}
                    present = any(_target_present(h, target) for h in kept)
                    target_cases.append({"id": case["id"], "target": target, "present": present})
                    if not present:
                        target_passes += 1
                elif expect == "no_hits":
                    no_answer_cases.append(
                        {"id": case["id"], "returned": len(kept)}
                    )
                    if not kept:
                        no_answer_passes += 1
                details.append(
                    {
                        "id": case["id"],
                        "scope": "governance",
                        "expect": expect,
                        "returned": hit_details,
                    }
                )

        results[mode_name] = {
            "gated": gated,
            "lifecycle_fixture_applied": apply_lifecycle,
            "core": {
                "cases": core_total,
                "hit_at_5": round(core_hits / core_total, 4) if core_total else None,
                "mrr_at_5": round(sum(reciprocal_ranks) / core_total, 4) if core_total else None,
                "blocked_gold_cases": blocked_gold_cases,
            },
            "governance": {
                "cases": len([c for c in cases if c.get("scope") == "governance"]),
                "returned_hits": all_hits,
                "policy_leak_rate_at_5": round(policy_leaks / all_hits, 4) if all_hits else None,
                "forbidden_case_pass_rate": (
                    round(forbidden_passes / len(forbidden_cases), 4) if forbidden_cases else None
                ),
                "retraction_leak_rate_at_5": (
                    round(retraction_leaks / all_hits, 4) if all_hits else None
                ),
                "target_case_pass_rate": (
                    round(target_passes / len(target_cases), 4) if target_cases else None
                ),
                "no_answer_case_pass_rate": (
                    round(no_answer_passes / len(no_answer_cases), 4)
                    if no_answer_cases else None
                ),
                "forbidden_cases": forbidden_cases,
                "target_cases": target_cases,
                "no_answer_cases": no_answer_cases,
            },
            "evidence": {
                "returned_hits": all_hits,
                "locator_coverage_at_5": (
                    round(locator_hits / all_hits, 4) if all_hits else None
                ),
                "approved_source_rate_at_5": (
                    round(approved_source_hits / all_hits, 4) if all_hits else None
                ),
            },
        }
        case_details[mode_name] = details

    dataset_sha = _sha256(Path(cases_path))
    return {
        "schema": "knowledge-governance-eval-result-v1",
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "registry": str(registry),
        "corpus_mode": corpus_mode,
        "corpus_records": len(corpus.rows),
        "dataset": str(cases_path),
        "dataset_sha256": dataset_sha,
        "lifecycle_fixture": str(lifecycle_path),
        "lifecycle_fixture_sha256": _sha256(Path(lifecycle_path)),
        "policy": str(policy_path or "default"),
        "modes": results,
        "cases": case_details,
    }


def _stable_metrics(report: Dict[str, Any]) -> Dict[str, Any]:
    """基线只保留稳定指标，不保存逐条命中文本。"""
    stable = {}
    for mode, data in report["modes"].items():
        stable[mode] = {
            "core": {
                "cases": data["core"]["cases"],
                "hit_at_5": data["core"]["hit_at_5"],
                "mrr_at_5": data["core"]["mrr_at_5"],
            },
            "governance": {
                "cases": data["governance"]["cases"],
                "policy_leak_rate_at_5": data["governance"]["policy_leak_rate_at_5"],
                "forbidden_case_pass_rate": data["governance"]["forbidden_case_pass_rate"],
                "retraction_leak_rate_at_5": data["governance"]["retraction_leak_rate_at_5"],
                "target_case_pass_rate": data["governance"]["target_case_pass_rate"],
                "no_answer_case_pass_rate": data["governance"].get("no_answer_case_pass_rate"),
            },
            "evidence": dict(data.get("evidence") or {}),
        }
    return stable


def compare_baseline(report: Dict[str, Any], baseline_path: Path) -> Dict[str, Any]:
    if not baseline_path.exists():
        return {"status": "baseline_missing"}
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    if baseline.get("dataset_sha256") != report.get("dataset_sha256"):
        return {
            "status": "dataset_changed",
            "baseline_dataset_sha256": baseline.get("dataset_sha256"),
            "current_dataset_sha256": report.get("dataset_sha256"),
            "note": "评测集已变化，不能直接比较；必须单列说明改动前后差异。",
        }
    old = baseline.get("modes") or {}
    current = _stable_metrics(report)
    deltas: Dict[str, Any] = {}
    for mode, metrics in current.items():
        old_metrics = old.get(mode) or {}
        delta_mode = {}
        for section in ("core", "governance"):
            for key, value in (metrics.get(section) or {}).items():
                old_value = (old_metrics.get(section) or {}).get(key)
                if isinstance(value, (int, float)) and isinstance(old_value, (int, float)):
                    delta_mode[f"{section}.{key}"] = round(value - old_value, 4)
        deltas[mode] = delta_mode
    return {"status": "ok", "deltas": deltas}


def main() -> int:
    parser = argparse.ArgumentParser(description="知识检索固定评测")
    parser.add_argument("--registry", required=True, help="影子 registry.sqlite3 路径")
    parser.add_argument("--cases", default=str(DEFAULT_CASES))
    parser.add_argument("--lifecycle", default=str(DEFAULT_LIFECYCLE))
    parser.add_argument("--policy", default=None)
    parser.add_argument("--corpus", choices=["live", "all"], default="live")
    parser.add_argument("--output-dir", default=str(DEFAULT_REPORT_DIR))
    parser.add_argument("--baseline", default=str(DEFAULT_BASELINE))
    parser.add_argument("--write-baseline", action="store_true")
    parser.add_argument("--force", action="store_true", help="覆盖已有基线（需明确理由）")
    args = parser.parse_args()

    report = evaluate(
        registry=Path(args.registry),
        cases_path=Path(args.cases),
        lifecycle_path=Path(args.lifecycle),
        policy_path=Path(args.policy) if args.policy else None,
        corpus_mode=args.corpus,
    )

    out = Path(args.output_dir) / datetime.now().strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    baseline_path = Path(args.baseline)
    comparison = compare_baseline(report, baseline_path)
    if args.write_baseline:
        if baseline_path.exists() and not args.force:
            print(f"基线已存在: {baseline_path}；如确需覆盖请加 --force 并说明理由",
                  file=sys.stderr)
            return 2
        baseline = {
            "schema": "knowledge-governance-baseline-v1",
            "created_at": report["created_at"],
            "dataset_sha256": report["dataset_sha256"],
            "lifecycle_fixture_sha256": report["lifecycle_fixture_sha256"],
            "corpus_mode": report["corpus_mode"],
            "corpus_records": report["corpus_records"],
            "modes": _stable_metrics(report),
        }
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        baseline_path.write_text(
            json.dumps(baseline, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(f"已写入基线: {baseline_path}")

    summary = {
        "report": str(out / "report.json"),
        "dataset_sha256": report["dataset_sha256"],
        "corpus_records": report["corpus_records"],
        "metrics": _stable_metrics(report),
        "baseline_comparison": comparison,
    }
    (out / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
