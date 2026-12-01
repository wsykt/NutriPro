# -*- coding: utf-8 -*-
"""固定证据包（Fixed Evidence Pack）。

存在理由
--------
研究与写作原先各自调用检索：研究产物只留痕，写作段由 ``run_pipeline`` 再检一次。
两段之间没有共同证据版本，外部检索结果一变，正文引用的来源就可能与研究结论对不上
（docs/267 P2-01）。本模块把一次研究的可用证据冻结成**带版本与摘要**的证据包，
写作与核查只读这一份，固定模式下不允许内部重新检索替换材料。

边界（必须保留）
----------------
1. 证据包只保证"同一批材料、同一编号、同一版本"，**不证明材料真实、正确或适用**；
2. 校验是结构性的：ID 唯一、locator 存在、用途允许、摘要未变、撤回即拒绝；
   它不做语义蕴含判断，也不代替专业审核；
3. 任何缺失、撤回、篡改、图表版本漂移都返回带错误码的失败，
   不通过"跳过该条"或"补一条默认来源"放行。
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCHEMA = "fixed-evidence-pack-v1"
CHART_SCHEMA = "fixed-evidence-chart-bundle-v1"
PACK_DIRNAME = "evidence-packs"

CAPABILITY_BOUNDARY: Dict[str, Any] = {
    "scope": "structural_evidence_binding_only",
    "medical_review_complete": False,
    "independent_semantic_review": False,
    "professional_approval": False,
    "automatic_publication_allowed": False,
    "note": ("固定证据包只保证研究、写作、核查使用同一批证据 ID、locator 与版本；"
             "它不判断结论是否医学正确，也不做独立语义审核，不能据此宣称专业审核通过。"),
}

_REVOKED_STATES = {"revoked", "withdrawn", "retracted", "rejected", "撤回", "已撤回"}


class FixedEvidenceError(ValueError):
    """带稳定错误码的证据包失败，runner 会把 ``code`` 落进任务结果。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------- 序列化

def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def record_digest(record: Dict[str, Any]) -> str:
    return sha256_text(canonical_json(record))


def _normalize_usages(value: Any) -> List[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    return sorted({str(item) for item in value if str(item).strip()})


def _web_ref_id(record: Dict[str, Any]) -> str:
    if record.get("pmid"):
        return f"PMID:{record['pmid']}"
    if record.get("doi"):
        return f"DOI:{record['doi']}"
    if record.get("url"):
        return f"URL:{record['url']}"
    return str(record.get("id") or "")


def _local_ref_id(record: Dict[str, Any]) -> str:
    local_id = str(record.get("document_id") or record.get("card_id") or "")
    return f"LOCAL:{local_id}" if local_id else ""


def evidence_id_for(record: Dict[str, Any], kind: str) -> str:
    if kind == "web":
        return _web_ref_id(record)
    card_id = str(record.get("card_id") or "").strip()
    if card_id:
        return f"CARD:{card_id}"
    document_id = str(record.get("document_id") or "").strip()
    return f"LOCAL:{document_id}" if document_id else ""


def _record_version(record: Dict[str, Any], kind: str) -> str:
    keys = ("version", "card_version", "content_version", "ingest_time", "pubdate") \
        if kind == "local" else ("version", "pubdate", "source_api")
    for key in keys:
        value = str(record.get(key) or "").strip()
        if value:
            return value
    return "unversioned"


def _source_label(record: Dict[str, Any], kind: str) -> str:
    if kind == "local":
        for key in ("source_channel", "journal", "source_file", "source_type"):
            value = str(record.get(key) or "").strip()
            if value:
                return value
        return "本地知识库"
    for key in ("source_api", "journal", "source_channel"):
        value = str(record.get(key) or "").strip()
        if value:
            return value
    return "网络文献"


def _source_detail(record: Dict[str, Any], kind: str) -> Dict[str, Any]:
    if kind == "local":
        return {key: str(record.get(key) or "") for key in
                ("title", "authors", "pubdate", "source_file", "source_channel")}
    return {key: str(record.get(key) or "") for key in
            ("title", "authors", "journal", "pubdate", "url", "pmid", "doi", "source_api")}


def _locator(record: Dict[str, Any], kind: str) -> Dict[str, str]:
    if kind == "local":
        return {key: str(record.get(key) or "") for key in ("locator", "page", "source_file")}
    return {key: str(record.get(key) or "") for key in ("pmid", "doi", "url")}


def _revoked_state(record: Dict[str, Any]) -> str:
    if record.get("revoked"):
        return "revoked"
    for key in ("status", "review_status"):
        state = str(record.get(key) or "").strip().lower()
        if state in _REVOKED_STATES:
            return state
    return ""


def _population(record: Dict[str, Any], group: str) -> Dict[str, str]:
    return {"group": str(record.get("group") or group or ""),
            "sub_group": str(record.get("sub_group") or "")}


# ---------------------------------------------------------------- 图表包

def chart_bundle_from_ledger(ledger: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """把核心论断的数值/来源固化成图表包；用于发现版本或数值漂移。

    只收录机械可比对的字段，不复制整份 profile，避免无关字段造成假漂移。
    """
    ledger = ledger or {}
    charts: List[Dict[str, Any]] = []
    for claim in sorted(ledger.get("claims") or [], key=lambda item: str(item.get("claim_id"))):
        bindings = []
        for binding in claim.get("bindings") or []:
            bindings.append({
                "source_pmid": str(binding.get("source_pmid") or ""),
                "source_content_sha256": str(binding.get("source_content_sha256") or ""),
                "normalized_content_sha256": str(binding.get("normalized_content_sha256") or ""),
                "offset_basis": str(binding.get("offset_basis") or ""),
            })
        bindings.sort(key=lambda item: canonical_json(item))
        charts.append({
            "chart_id": str(claim.get("claim_id") or ""),
            "values": claim.get("values"),
            "unit": claim.get("unit"),
            "basis": claim.get("basis"),
            "source_pmid": str(claim.get("source_pmid") or ""),
            "binding_status": str(claim.get("binding_status") or ""),
            "bindings": bindings,
        })
    return {
        "schema": CHART_SCHEMA,
        "configured": bool(ledger.get("configured")),
        "profile": str(ledger.get("profile") or ""),
        "profile_version": str(ledger.get("profile_version") or ""),
        "profile_sha256": str(ledger.get("profile_sha256") or ""),
        "charts": charts,
    }


def chart_digest(bundle: Dict[str, Any]) -> str:
    return sha256_text(canonical_json(bundle))


# ---------------------------------------------------------------- 构建

def build_pack(*, cards: List[Dict[str, Any]], web_materials: List[Dict[str, Any]],
               citation_slots: List[Dict[str, Any]], claim_ledger: Dict[str, Any],
               topic: str, group: str, persona: str = "",
               gaps: Optional[List[Dict[str, Any]]] = None,
               excluded_sources: Optional[List[Dict[str, Any]]] = None,
               pipeline_version: str = "", collector: str = "research") -> Dict[str, Any]:
    """把一次研究的证据冻结成包。引用槽必须能与证据条目一一对应。"""
    items: List[Dict[str, Any]] = []
    excluded: List[Dict[str, Any]] = list(excluded_sources or [])
    for record in web_materials or []:
        items.append(_item(record, "web", group))
    for record in cards or []:
        items.append(_item(record, "local", group))

    kept: List[Dict[str, Any]] = []
    for item in items:
        if not item["evidence_id"]:
            excluded.append({"kind": item["kind"],
                             "ref": str(item["record"].get("title") or ""),
                             "reason": "missing_evidence_identity"})
            continue
        kept.append(item)
    items = kept

    by_ref: Dict[str, List[Dict[str, Any]]] = {}
    for item in items:
        by_ref.setdefault(item["ref_id"], []).append(item)

    slots: List[Dict[str, Any]] = []
    for slot in citation_slots or []:
        ref_id = str(slot.get("ref_id") or "")
        candidates = [entry for entry in by_ref.get(ref_id, [])
                      if entry["citation_slot"] is None]
        if not candidates:
            raise FixedEvidenceError(
                "fixed_evidence_slot_unmapped",
                f"引用槽 {slot.get('n')} 的来源 {ref_id or '<empty>'} 无法在证据条目中定位；"
                "拒绝生成可能对不上的固定证据包")
        item = candidates[0]
        item["citation_slot"] = int(slot.get("n"))
        slots.append({"n": int(slot.get("n")), "kind": item["kind"],
                      "ref_id": ref_id, "evidence_id": item["evidence_id"]})

    slots.sort(key=lambda entry: entry["n"])
    if [entry["n"] for entry in slots] != list(range(1, len(slots) + 1)):
        raise FixedEvidenceError(
            "fixed_evidence_slot_unmapped",
            "引用槽编号必须从 1 开始连续；当前编号不连续，拒绝冻结")

    bundle = chart_bundle_from_ledger(claim_ledger)
    payload = {
        "schema": SCHEMA,
        "topic": topic,
        "group": group,
        "persona": persona or group,
        "pipeline_version": pipeline_version,
        "collector": collector,
        "items": items,
        "citation_slots": slots,
        "chart_bundle": bundle,
        "chart_digest": chart_digest(bundle),
        "gaps": list(gaps or []),
        "excluded_sources": excluded,
        "capability_boundary": CAPABILITY_BOUNDARY,
    }
    evidence_version = sha256_text(canonical_json(_digest_payload(payload)))
    pack = dict(payload)
    pack["pack_id"] = f"fep-{evidence_version[:16]}"
    pack["evidence_version"] = evidence_version
    pack["summary"] = _summary(pack)
    pack["status"] = pack["summary"]["status"]
    return pack


def _item(record: Dict[str, Any], kind: str, group: str) -> Dict[str, Any]:
    record_copy = copy.deepcopy(record)
    usages = _normalize_usages(record_copy.get("allowed_usages"))
    if kind == "web" and not usages:
        usages = ["public_citation"]
    return {
        "evidence_id": evidence_id_for(record_copy, kind),
        "kind": kind,
        "ref_id": _web_ref_id(record_copy) if kind == "web" else _local_ref_id(record_copy),
        "citation_slot": None,
        "source": _source_label(record_copy, kind),
        "source_detail": _source_detail(record_copy, kind),
        "locator": _locator(record_copy, kind),
        "version": _record_version(record_copy, kind),
        "allowed_usages": usages,
        "population": _population(record_copy, group),
        "record_digest": record_digest(record_copy),
        "record": record_copy,
    }


def _digest_payload(pack: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "schema": pack.get("schema"),
        "topic": pack.get("topic"),
        "group": pack.get("group"),
        "persona": pack.get("persona"),
        "pipeline_version": pack.get("pipeline_version"),
        "items": pack.get("items"),
        "citation_slots": pack.get("citation_slots"),
        "chart_digest": pack.get("chart_digest"),
        "gaps": pack.get("gaps"),
        "excluded_sources": pack.get("excluded_sources"),
    }


def _summary(pack: Dict[str, Any]) -> Dict[str, Any]:
    items = pack.get("items") or []
    slots = pack.get("citation_slots") or []
    local_items = [item for item in items if item.get("kind") == "local"]
    web_items = [item for item in items if item.get("kind") == "web"]
    local_citable = [item for item in local_items if item.get("citation_slot")]
    web_citable = [item for item in web_items if item.get("citation_slot")]
    gaps = pack.get("gaps") or []
    excluded = pack.get("excluded_sources") or []
    if not slots:
        status = "insufficient"
    elif gaps or excluded or any(item.get("citation_slot") is None for item in items):
        status = "partial"
    else:
        status = "ready"
    return {
        "status": status,
        "evidence_items": len(items),
        "citation_slots": len(slots),
        "local_items": len(local_items),
        "web_items": len(web_items),
        "local_citable": len(local_citable),
        "web_citable": len(web_citable),
        "local_with_locator": sum(1 for item in local_citable
                                  if item.get("locator", {}).get("locator")),
        "gaps": len(gaps),
        "excluded_sources": len(excluded),
        "sources": sorted({str(item.get("source") or "") for item in items if item.get("source")}),
        "evidence_ids": [item["evidence_id"] for item in items],
        "slot_ref_ids": [slot["ref_id"] for slot in slots],
        "pipeline_version": pack.get("pipeline_version"),
    }


# ---------------------------------------------------------------- 校验

def validate_pack(pack: Dict[str, Any], *, expected_topic: Optional[str] = None,
                  expected_group: Optional[str] = None,
                  expected_version: Optional[str] = None,
                  require_citable: bool = True) -> Dict[str, Any]:
    """结构校验。任何不满足都抛 ``FixedEvidenceError``，不做静默修补。"""
    if not isinstance(pack, dict):
        raise FixedEvidenceError("fixed_evidence_pack_malformed", "证据包必须是对象")
    if pack.get("schema") != SCHEMA:
        raise FixedEvidenceError(
            "fixed_evidence_pack_schema_unsupported",
            f"不支持的证据包 schema：{pack.get('schema')!r}")
    for key in ("pack_id", "evidence_version", "items", "citation_slots", "chart_bundle"):
        if key not in pack:
            raise FixedEvidenceError("fixed_evidence_pack_malformed", f"证据包缺少字段 {key}")
    if not isinstance(pack["items"], list) or not isinstance(pack["citation_slots"], list):
        raise FixedEvidenceError("fixed_evidence_pack_malformed", "items/citation_slots 必须是数组")

    expected = sha256_text(canonical_json(_digest_payload(pack)))
    if expected != pack["evidence_version"]:
        raise FixedEvidenceError(
            "fixed_evidence_pack_digest_mismatch",
            "证据包摘要与内容不一致（被篡改或序列化改变）；拒绝使用")
    if pack.get("pack_id") != f"fep-{expected[:16]}":
        raise FixedEvidenceError("fixed_evidence_pack_digest_mismatch", "pack_id 与证据版本不一致")
    if expected_version and expected_version != pack["evidence_version"]:
        raise FixedEvidenceError(
            "fixed_evidence_pack_version_mismatch",
            f"证据版本不一致：期望 {expected_version}，实际 {pack['evidence_version']}")
    if expected_topic and str(pack.get("topic") or "") != str(expected_topic):
        raise FixedEvidenceError(
            "fixed_evidence_population_mismatch",
            f"证据包主题={pack.get('topic')!r} 与本次主题={expected_topic!r} 不一致")
    if expected_group and str(pack.get("group") or "") != str(expected_group):
        raise FixedEvidenceError(
            "fixed_evidence_population_mismatch",
            f"证据包人群={pack.get('group')!r} 与本次人群={expected_group!r} 不一致")

    bundle = pack.get("chart_bundle")
    if not isinstance(bundle, dict) or bundle.get("schema") != CHART_SCHEMA:
        raise FixedEvidenceError("fixed_evidence_pack_malformed", "图表包结构不合法")
    if chart_digest(bundle) != pack.get("chart_digest"):
        raise FixedEvidenceError(
            "fixed_evidence_chart_digest_drift", "图表包摘要与 chart_digest 不一致")

    seen_ids = set()
    for item in pack["items"]:
        _validate_item(item, seen_ids)

    slot_numbers = []
    for slot in pack["citation_slots"]:
        number = slot.get("n")
        if not isinstance(number, int) or number < 1:
            raise FixedEvidenceError("fixed_evidence_slot_mismatch", "引用槽编号必须是正整数")
        if slot.get("evidence_id") not in seen_ids:
            raise FixedEvidenceError(
                "fixed_evidence_slot_mismatch",
                f"引用槽 {number} 指向不存在的证据 {slot.get('evidence_id')!r}")
        slot_numbers.append(number)
    if slot_numbers != list(range(1, len(slot_numbers) + 1)):
        raise FixedEvidenceError("fixed_evidence_slot_mismatch", "引用槽编号必须从 1 连续")
    if require_citable and not slot_numbers:
        raise FixedEvidenceError(
            "fixed_evidence_pack_insufficient",
            "证据包没有可引用条目：不编造来源，写作与核查在此阻断")
    return pack


def _validate_item(item: Dict[str, Any], seen_ids: set) -> None:
    if not isinstance(item, dict):
        raise FixedEvidenceError("fixed_evidence_pack_malformed", "证据条目必须是对象")
    evidence_id = str(item.get("evidence_id") or "")
    if not evidence_id:
        raise FixedEvidenceError("fixed_evidence_item_missing", "证据条目缺少 evidence_id")
    if evidence_id in seen_ids:
        raise FixedEvidenceError("fixed_evidence_item_missing", f"证据 ID 重复：{evidence_id}")
    seen_ids.add(evidence_id)
    if item.get("kind") not in {"local", "web"}:
        raise FixedEvidenceError("fixed_evidence_pack_malformed", f"{evidence_id} 的 kind 不合法")
    record = item.get("record")
    if not isinstance(record, dict):
        raise FixedEvidenceError("fixed_evidence_item_missing", f"{evidence_id} 缺少原始记录")
    if record_digest(record) != item.get("record_digest"):
        raise FixedEvidenceError(
            "fixed_evidence_item_digest_mismatch",
            f"{evidence_id} 的记录内容与摘要不一致（被篡改）；拒绝使用")

    revoked = _revoked_state(record)
    if revoked:
        raise FixedEvidenceError(
            "fixed_evidence_item_revoked",
            f"证据 {evidence_id} 状态为 {revoked}；撤回证据不得继续进入写作或核查")

    if not str(record.get("content") or "").strip():
        raise FixedEvidenceError("fixed_evidence_item_unusable", f"证据 {evidence_id} 没有正文内容")
    if item.get("kind") == "web":
        from services.article_evidence import literature_content_issue

        issue = literature_content_issue(record)
        if issue:
            raise FixedEvidenceError(
                "fixed_evidence_item_unusable", f"证据 {evidence_id} 内容不可用：{issue}")
    elif item.get("citation_slot") is not None:
        if "public_citation" not in (item.get("allowed_usages") or []):
            raise FixedEvidenceError(
                "fixed_evidence_item_unusable",
                f"本地证据 {evidence_id} 的用途不包含 public_citation")
        if not str(item.get("locator", {}).get("locator") or "").strip():
            raise FixedEvidenceError(
                "fixed_evidence_item_unusable",
                f"本地证据 {evidence_id} 缺少 locator；宁可不出引用，也不给假页码")
        if "verified_web_excerpt" in record:
            from services.article_evidence import local_article_content_issue

            issue = local_article_content_issue(record)
            if issue:
                raise FixedEvidenceError(
                    "fixed_evidence_item_unusable", f"网页证据 {evidence_id} 内容不可用：{issue}")


def verify_chart_digest(pack: Dict[str, Any], ledger: Dict[str, Any]) -> str:
    """写作阶段的论断台账必须生成同一图表包，否则视为版本漂移。"""
    current = chart_digest(chart_bundle_from_ledger(ledger))
    if current != pack.get("chart_digest"):
        raise FixedEvidenceError(
            "fixed_evidence_chart_digest_drift",
            "写作阶段重建的核心论断/图表与证据包不一致（配置或数值版本漂移）；已阻断")
    return current


# ---------------------------------------------------------------- 读取

def unpack_records(pack: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """按证据包返回 ``(kb_cards, web_materials)`` 的深拷贝。"""
    cards: List[Dict[str, Any]] = []
    web: List[Dict[str, Any]] = []
    for item in pack.get("items") or []:
        record = copy.deepcopy(item["record"])
        if item.get("kind") == "local":
            cards.append(record)
        else:
            web.append(record)
    return cards, web


def restore_slots(pack: Dict[str, Any], cards: List[Dict[str, Any]],
                  web_materials: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按证据包记录的编号重建 ``citation_slots``，编号与来源都不重新分配。"""
    by_id: Dict[str, Dict[str, Any]] = {}
    for item in pack.get("items") or []:
        by_id[item["evidence_id"]] = copy.deepcopy(item["record"])
    slots: List[Dict[str, Any]] = []
    for slot in pack.get("citation_slots") or []:
        record = by_id.get(slot.get("evidence_id"))
        if record is None:
            raise FixedEvidenceError(
                "fixed_evidence_slot_mismatch",
                f"引用槽 {slot.get('n')} 找不到证据记录")
        slots.append({"n": int(slot["n"]), "kind": slot["kind"],
                      "ref_id": slot["ref_id"], "record": record})
    return slots


def pack_records(pack: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [copy.deepcopy(item["record"]) for item in pack.get("items") or []]


# ---------------------------------------------------------------- 持久化

def pack_root(default_output_dir: Optional[str] = None) -> Path:
    return Path(os.getenv("TEAM_EVIDENCE_PACK_DIR")
                or Path(default_output_dir or ".") / PACK_DIRNAME)


def persist_pack(pack: Dict[str, Any], root: Path | str) -> Path:
    """按 ``pack_id`` 幂等落盘：同一版本重复写内容相同。"""
    directory = Path(root) / str(pack["pack_id"])
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "pack.json"
    _atomic_write(path, canonical_pretty(pack))
    _atomic_write(directory / "summary.json", canonical_pretty(pack.get("summary") or {}))
    return path


def canonical_pretty(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, default=str)


def _atomic_write(path: Path, text: str) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def load_pack(path: Path | str) -> Dict[str, Any]:
    target = Path(path)
    if target.is_dir():
        target = target / "pack.json"
    if not target.exists():
        raise FixedEvidenceError(
            "fixed_evidence_pack_missing", f"证据包文件不存在：{target}")
    try:
        pack = json.loads(target.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - 损坏的证据包必须报错而不是重建
        raise FixedEvidenceError(
            "fixed_evidence_pack_malformed", f"证据包无法解析：{exc}") from None
    pack.setdefault("pack_path", str(target))
    return pack


def resolve_pack(reference: Any, *, expected_version: Optional[str] = None,
                 expected_topic: Optional[str] = None,
                 expected_group: Optional[str] = None) -> Dict[str, Any]:
    """接受内联证据包或持久化引用（``{"pack_path": ...}`` / 路径字符串）。"""
    if isinstance(reference, dict) and reference.get("schema") == SCHEMA \
            and isinstance(reference.get("items"), list):
        pack = copy.deepcopy(reference)
    elif isinstance(reference, dict):
        path = reference.get("pack_path") or reference.get("path")
        if not path:
            raise FixedEvidenceError(
                "fixed_evidence_pack_malformed", "证据包引用缺少 pack_path")
        pack = load_pack(path)
        if reference.get("evidence_version") and \
                reference["evidence_version"] != pack.get("evidence_version"):
            raise FixedEvidenceError(
                "fixed_evidence_pack_version_mismatch",
                "引用的证据版本与文件内容不一致；拒绝使用")
    elif isinstance(reference, (str, os.PathLike)):
        pack = load_pack(reference)
    else:
        raise FixedEvidenceError("fixed_evidence_pack_malformed", "无法识别的证据包引用")
    return validate_pack(pack, expected_topic=expected_topic,
                         expected_group=expected_group,
                         expected_version=expected_version)


def pack_reference(pack: Dict[str, Any]) -> Dict[str, Any]:
    """交给下游的最小引用；不含整包内容，避免任务载荷膨胀。

    ``records_sha256`` 与核查段 ``evidence_identity.records_sha256`` 同一算法，
    用于证明研究、写作、核查读到的是同一批记录，而不只是同一个版本号。
    """
    records = pack_records(pack)
    return {
        "schema": SCHEMA,
        "pack_id": pack.get("pack_id"),
        "evidence_version": pack.get("evidence_version"),
        "records_sha256": record_digest(sorted(records, key=record_digest)),
        "chart_digest": pack.get("chart_digest"),
        "pack_path": pack.get("pack_path"),
        "status": pack.get("status"),
        "summary": pack.get("summary") or {},
    }
