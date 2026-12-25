#!/usr/bin/env python3
"""case.json output_contract 显式适配器（纯 Python 3 标准库）。

逐项解析 /input/case.json 的真实 output_contract 字段，生成结构化映射文件
contract_values.json，明确区分每个字段的来源状态：
- present:    由实际运行产物直接计算或验证得到
- inferred:   由标准产物结构与规则派生（含说明）
- unresolved: 当前输入或运行结果无法确定，诚实保留 null/说明，绝不臆造或吞掉歧义
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

META_CONTRACT_KEYS = {"required_fields", "fields", "schema", "description", "notes", "format", "type", "properties"}


def extract_contract_keys(case_data: Dict[str, Any]) -> Tuple[str, List[str], Dict[str, Any]]:
    """返回 (case_id, ordered_contract_keys, raw_contract_spec)。"""
    case_id = str(case_data.get("case_id") or case_data.get("id") or "unknown_case")
    contract = case_data.get("output_contract")
    keys: List[str] = []
    if isinstance(contract, dict):
        req = contract.get("required_fields")
        if isinstance(req, list):
            keys.extend(str(k) for k in req if isinstance(k, str))
        props = contract.get("properties")
        if isinstance(props, dict):
            keys.extend(str(k) for k in props.keys() if isinstance(k, str))
        fmap = contract.get("fields")
        if isinstance(fmap, dict):
            keys.extend(str(k) for k in fmap.keys() if isinstance(k, str))
        for k in contract.keys():
            if k not in META_CONTRACT_KEYS:
                keys.append(str(k))
    elif isinstance(contract, list):
        keys.extend(str(k) for k in contract if isinstance(k, str))
    # 确保最小通用追溯字段始终在列
    for core_k in ("case_id", "status", "sources", "uncertainty", "change_records"):
        if core_k not in keys:
            keys.append(core_k)
    ordered = list(dict.fromkeys(keys))
    return case_id, ordered, (contract if isinstance(contract, (dict, list)) else {})


def build_contract_values(
    case_data: Dict[str, Any],
    evidence: Optional[Dict[str, Any]] = None,
    verification: Optional[Dict[str, Any]] = None,
    artifact_names: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """根据真实证据生成 contract_values.json 与可直接回填 result.json 的字段值。"""
    case_id, keys, raw_spec = extract_contract_keys(case_data)
    fields_out: Dict[str, Dict[str, Any]] = {}
    resolved_result: Dict[str, Any] = {}

    if evidence is None:
        for k in keys:
            if k == "case_id":
                fields_out[k] = {"value": case_id, "provenance": "present", "source": "case.json"}
                resolved_result[k] = case_id
            elif k == "status":
                fields_out[k] = {"value": "partial", "provenance": "inferred", "source": "initial_inspection_only"}
                resolved_result[k] = "partial"
            else:
                fields_out[k] = {"value": None, "provenance": "unresolved", "source": "pending_plan_and_execution"}
                resolved_result[k] = None
        return {
            "case_id": case_id,
            "raw_contract_spec": raw_spec,
            "summary_counts": {
                "present": sum(1 for v in fields_out.values() if v["provenance"] == "present"),
                "inferred": sum(1 for v in fields_out.values() if v["provenance"] == "inferred"),
                "unresolved": sum(1 for v in fields_out.values() if v["provenance"] == "unresolved"),
            },
            "fields": fields_out,
            "result_payload": resolved_result,
        }

    meta = evidence.get("metadata", {})
    rc = (evidence.get("cleaning_audit") or {}).get("row_conservation", {})
    analyses = evidence.get("analyses") or []
    notes = evidence.get("uncertainty_notes") or []
    ver_ok = bool((verification or {}).get("overall_passed"))
    art_list = artifact_names or [
        "raw_snapshot.csv", "cleaned.csv", "row_quality.csv",
        "analysis_evidence.json", "contract_values.json",
        "report.md", "result.json", "run.log",
    ]
    sources_val = [{"path": meta.get("source_path"), "sha256": meta.get("source_sha256"), "kind": meta.get("source_type")}]
    changes_val = [{
        "duplicate_policy": (evidence.get("cleaning_audit") or {}).get("duplicate_policy"),
        "exact_duplicates_removed": rc.get("n_exact_duplicates_removed", 0),
        "pk_conflict_quarantined": rc.get("n_pk_conflict_quarantined", 0),
        "chart_backend": (evidence.get("chart_backend") or {}).get("backend"),
    }]

    for k in keys:
        kl = k.lower()
        if k == "case_id":
            val, prov, src = case_id, "present", "case.json"
        elif k == "status":
            has_unresolved_note = any("UNKNOWN_NEEDS_CONFIRMATION" in n for n in notes)
            val = "complete" if ver_ok else "partial"
            prov = "present" if ver_ok else "inferred"
            src = "verify_analysis.py" + ("; unconfirmed_units_flagged" if has_unresolved_note else "")
        elif kl in ("sources", "source", "inputs", "data_sources"):
            val, prov, src = sources_val, "present", "analysis_evidence.json:metadata"
        elif kl in ("uncertainty", "uncertainties", "limitations", "warnings", "exceptions", "issues", "manual_review"):
            val, prov, src = notes, "present", "analysis_evidence.json:uncertainty_notes"
        elif kl in ("change_records", "changes", "cleaning_changes", "audit_log"):
            val, prov, src = changes_val, "present", "cleaning_audit.json:row_conservation"
        elif kl in ("summary", "conclusion", "interpretation", "executive_summary"):
            val = (
                f"已完成 {case_id} 显式计划分析：原始 {rc.get('n_raw')} 行 → 分析 {rc.get('n_analysis_ready')} 行"
                f"（去重 {rc.get('n_exact_duplicates_removed')}，冲突隔离 {rc.get('n_pk_conflict_quarantined')}），"
                f"共 {len(analyses)} 项统计分析，核验 overall_passed={ver_ok}。"
            )
            prov, src = "inferred", "derived_from_analysis_evidence"
        elif kl in ("results", "analysis", "analysis_results", "outputs", "main_results", "findings"):
            val = {
                "analysis_evidence_path": "analysis_evidence.json",
                "report_path": "report.md",
                "cleaned_data_path": "cleaned.csv",
                "row_quality_path": "row_quality.csv",
                "contract_values_path": "contract_values.json",
                "n_analyses": len(analyses),
                "row_conservation": rc,
            }
            prov, src = "present", "analysis_evidence.json"
        elif kl in ("artifacts", "files", "deliverables"):
            val, prov, src = art_list, "present", "output_directory_inventory"
        elif kl in ("metrics", "statistics", "stats", "quantitative_results"):
            val = {"row_conservation": rc, "n_analyses": len(analyses)}
            prov, src = "inferred", "analysis_evidence.json"
        elif kl in ("quality_checks", "qc", "audit", "cleaning_audit", "data_quality"):
            val = evidence.get("cleaning_audit")
            prov, src = "present", "cleaning_audit.json"
        elif kl in ("sql_log", "sql_queries", "queries", "db_queries"):
            val = evidence.get("sql_query_log", [])
            prov, src = "present", "sql_query_log.json"
        elif kl in ("charts", "figures", "visualizations", "chart_recommendations"):
            val = evidence.get("chart_recommendations", [])
            prov, src = "present", "chart_recommendations.json"
        else:
            # 绝不盲猜未知自定义字段：诚实标为 unresolved，交由 Agent 根据 task.md 显式补填！
            val = None
            prov = "unresolved"
            src = "custom_contract_key_needs_explicit_mapping"
        fields_out[k] = {"value": val, "provenance": prov, "source": src}
        resolved_result[k] = val

    return {
        "case_id": case_id,
        "raw_contract_spec": raw_spec,
        "summary_counts": {
            "present": sum(1 for v in fields_out.values() if v["provenance"] == "present"),
            "inferred": sum(1 for v in fields_out.values() if v["provenance"] == "inferred"),
            "unresolved": sum(1 for v in fields_out.values() if v["provenance"] == "unresolved"),
        },
        "fields": fields_out,
        "result_payload": resolved_result,
    }


def write_contract_values(
    case_json_path: Path,
    out_path: Path,
    evidence: Optional[Dict[str, Any]] = None,
    verification: Optional[Dict[str, Any]] = None,
    artifact_names: Optional[List[str]] = None,
) -> Dict[str, Any]:
    case_data = json.loads(case_json_path.read_text(encoding="utf-8-sig")) if case_json_path.exists() else {}
    doc = build_contract_values(case_data, evidence=evidence, verification=verification, artifact_names=artifact_names)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return doc
