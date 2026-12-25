#!/usr/bin/env python3
"""case.json output_contract 显式适配器（纯标准库，过滤元说明键）。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

META_CONTRACT_KEYS = {
    "required_fields", "required", "required_files", "optional_fields", "optional_files",
    "fields", "properties", "schema", "$schema", "description", "notes", "note",
    "comments", "comment", "title", "version", "format", "type", "additionalProperties",
    "additional_properties", "examples", "example", "constraints", "rules", "guidelines",
    "instructions", "output_dir", "output_path", "filename", "encoding", "mime_type", "media_type",
}
CORE_TRACE_KEYS = ("case_id", "status", "sources", "uncertainty", "change_records")


def extract_contract_spec(case_data: Dict[str, Any]) -> Tuple[str, List[str], List[str], Any]:
    """返回 (case_id, required_keys, optional_keys, raw_contract_spec)。"""
    case_id = str(case_data.get("case_id") or case_data.get("id") or "unknown_case")
    contract = case_data.get("output_contract")
    req_in, opt_in, props, top = [], [], [], []
    if isinstance(contract, dict):
        for rk in ("required_fields", "required"):
            if isinstance(contract.get(rk), list):
                req_in.extend(str(k) for k in contract[rk] if isinstance(k, str))
        if isinstance(contract.get("optional_fields"), list):
            opt_in.extend(str(k) for k in contract["optional_fields"] if isinstance(k, str))
        if isinstance(contract.get("properties"), dict):
            props.extend(str(k) for k in contract["properties"] if isinstance(k, str))
        fm = contract.get("fields")
        if isinstance(fm, dict):
            props.extend(str(k) for k in fm if isinstance(k, str))
        elif isinstance(fm, list):
            for e in fm:
                if isinstance(e, str):
                    props.append(e)
                elif isinstance(e, dict) and isinstance(e.get("name"), str):
                    (opt_in if e.get("required") is False else props).append(e["name"])
        top = [str(k) for k in contract if k not in META_CONTRACT_KEYS]
    elif isinstance(contract, list):
        req_in = [str(k) for k in contract if isinstance(k, str)]
    opt_set = set(opt_in)
    base = ["case_id", *req_in, *top] if req_in else ["case_id", *props, *top]
    req_keys = [k for k in dict.fromkeys(base) if k == "case_id" or k not in opt_set]
    opt_pool = [*props, *opt_in] if req_in else opt_in
    opt_keys = [k for k in dict.fromkeys(opt_pool) if k not in req_keys]
    return case_id, req_keys, opt_keys, (contract if isinstance(contract, (dict, list)) else {})


def extract_contract_keys(case_data: Dict[str, Any]) -> Tuple[str, List[str], Any]:
    """兼容接口：(case_id, ordered_contract_keys, raw_contract_spec)。"""
    cid, req, opt, raw = extract_contract_spec(case_data)
    return cid, list(dict.fromkeys([*req, *CORE_TRACE_KEYS, *opt])), raw


def _wrap(raw_spec: Any, case_id: str, fields: Dict[str, Dict[str, Any]], payload: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "case_id": case_id, "raw_contract_spec": raw_spec,
        "summary_counts": {p: sum(1 for v in fields.values() if v["provenance"] == p) for p in ("present", "inferred", "unresolved")},
        "fields": fields, "result_payload": payload,
    }


def build_contract_values(
    case_data: Dict[str, Any], evidence: Optional[Dict[str, Any]] = None,
    verification: Optional[Dict[str, Any]] = None, artifact_names: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """生成 contract_values.json 与可回填 result.json 的字段值。"""
    case_id, req_keys, opt_keys, raw_spec = extract_contract_spec(case_data)
    opt_set = set(opt_keys)
    keys = list(dict.fromkeys([*req_keys, *CORE_TRACE_KEYS, *opt_keys]))
    fields_out: Dict[str, Dict[str, Any]] = {}
    payload: Dict[str, Any] = {}

    if evidence is None:
        for k in keys:
            if k == "case_id":
                e, payload[k] = {"value": case_id, "provenance": "present", "source": "case.json"}, case_id
            elif k == "status":
                e, payload[k] = {"value": "partial", "provenance": "inferred", "source": "initial_inspection_only"}, "partial"
            else:
                e = {"value": None, "provenance": "unresolved", "source": "pending_plan_and_execution"}
                if k not in opt_set:
                    payload[k] = None
            if k in opt_set:
                e["optional"] = True
            fields_out[k] = e
        return _wrap(raw_spec, case_id, fields_out, payload)

    meta = evidence.get("metadata", {})
    audit = evidence.get("cleaning_audit") or {}
    rc = audit.get("row_conservation", {})
    analyses = evidence.get("analyses") or []
    notes = evidence.get("uncertainty_notes") or []
    ver_ok = bool((verification or {}).get("overall_passed"))
    arts = artifact_names or [
        "raw_snapshot.csv", "cleaned.csv", "row_quality.csv", "analysis_evidence.json",
        "contract_values.json", "report.md", "result.json", "run.log",
    ]
    sources_val = [{"path": meta.get("source_path"), "sha256": meta.get("source_sha256"), "kind": meta.get("source_type")}]
    changes_val = [{
        "duplicate_policy": audit.get("duplicate_policy"),
        "exact_duplicates_removed": rc.get("n_exact_duplicates_removed", 0),
        "pk_conflict_quarantined": rc.get("n_pk_conflict_quarantined", 0),
        "chart_backend": (evidence.get("chart_backend") or {}).get("backend"),
    }]
    known = {
        "sources": (sources_val, "present", "analysis_evidence.json:metadata"),
        "uncertainty": (notes, "present", "analysis_evidence.json:uncertainty_notes"),
        "change_records": (changes_val, "present", "cleaning_audit.json:row_conservation"),
        "summary": (
            f"已完成 {case_id} 显式计划分析：原始 {rc.get('n_raw')} 行 → 分析 {rc.get('n_analysis_ready')} 行"
            f"（去重 {rc.get('n_exact_duplicates_removed')}，冲突隔离 {rc.get('n_pk_conflict_quarantined')}），"
            f"共 {len(analyses)} 项统计分析，核验 overall_passed={ver_ok}。",
            "inferred", "derived_from_analysis_evidence",
        ),
        "results": ({
            "analysis_evidence_path": "analysis_evidence.json", "report_path": "report.md",
            "cleaned_data_path": "cleaned.csv", "row_quality_path": "row_quality.csv",
            "contract_values_path": "contract_values.json", "n_analyses": len(analyses), "row_conservation": rc,
        }, "present", "analysis_evidence.json"),
        "artifacts": (arts, "present", "output_directory_inventory"),
        "metrics": ({"row_conservation": rc, "n_analyses": len(analyses)}, "inferred", "analysis_evidence.json"),
        "qc": (audit, "present", "cleaning_audit.json"),
        "sql": (evidence.get("sql_query_log", []), "present", "sql_query_log.json"),
        "charts": (evidence.get("chart_recommendations", []), "present", "chart_recommendations.json"),
    }
    aliases = {
        "source": "sources", "inputs": "sources", "data_sources": "sources",
        "uncertainties": "uncertainty", "limitations": "uncertainty", "warnings": "uncertainty",
        "exceptions": "uncertainty", "issues": "uncertainty", "manual_review": "uncertainty",
        "changes": "change_records", "cleaning_changes": "change_records", "audit_log": "change_records",
        "conclusion": "summary", "interpretation": "summary", "executive_summary": "summary",
        "analysis": "results", "analysis_results": "results", "outputs": "results", "main_results": "results", "findings": "results",
        "files": "artifacts", "deliverables": "artifacts",
        "statistics": "metrics", "stats": "metrics", "quantitative_results": "metrics",
        "quality_checks": "qc", "audit": "qc", "cleaning_audit": "qc", "data_quality": "qc",
        "sql_log": "sql", "sql_queries": "sql", "queries": "sql", "db_queries": "sql",
        "figures": "charts", "visualizations": "charts", "chart_recommendations": "charts",
    }
    for k in keys:
        kl = k.lower()
        if k == "case_id":
            val, prov, src = case_id, "present", "case.json"
        elif k == "status":
            val, prov = ("complete", "present") if ver_ok else ("partial", "inferred")
            src = "verify_analysis.py" + ("; unconfirmed_units_flagged" if any("UNKNOWN_NEEDS_CONFIRMATION" in n for n in notes) else "")
        elif (canon := aliases.get(kl, kl)) in known:
            val, prov, src = known[canon]
        else:
            val, prov, src = None, "unresolved", "custom_contract_key_needs_explicit_mapping"
        e: Dict[str, Any] = {"value": val, "provenance": prov, "source": src}
        if k in opt_set:
            e["optional"] = True
        fields_out[k] = e
        if k not in opt_set or val is not None:
            payload[k] = val
    return _wrap(raw_spec, case_id, fields_out, payload)


def write_contract_values(
    case_json_path: Path, out_path: Path, evidence: Optional[Dict[str, Any]] = None,
    verification: Optional[Dict[str, Any]] = None, artifact_names: Optional[List[str]] = None,
) -> Dict[str, Any]:
    case_data = json.loads(case_json_path.read_text(encoding="utf-8")) if case_json_path.exists() else {}
    doc = build_contract_values(case_data, evidence=evidence, verification=verification, artifact_names=artifact_names)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return doc
