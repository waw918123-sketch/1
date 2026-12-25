#!/usr/bin/env python3
"""独立编辑核验脚本（失败返回非 0，输出 verification_report.json）。

核验维度：
1. 输入目录 SHA-256 不可变性（可选 --input-dir + --input-hashes）
2. .pptx ZIP/XML 完整性、.rels 无断链、[Content_Types].xml 覆盖
3. 母版 / 版式 / 主题 / 备注母版原始哈希零变更
4. 非目标页正文与备注哈希零变更
5. 科学数字/单位与源锚点一致（拦截 87.3% -> 87% 之类疑似取整与锚点丢失）
6. 图表引用编号完整性（拦截 Fig. 3 / 图 3 丢失）
7. chart_policy 合规性（拦截 cite_original_only 被臆造重绘、redraw_from_data 缺真实数据）
8. versions/ 快照与 slide_diff.json / change_log.json 真实一致
9. result.json 保留原始 case_id 与全部 output_contract 键
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from deck_diff import build_diff
from deck_io import (
    atomic_write_json,
    extract_contract_keys,
    normalize_token_key,
    parse_pptx,
    safe_read_json,
    sha256_file,
    utc_now_iso,
    validate_pptx_integrity,
)


def _add_check(checks: list[dict[str, Any]], name: str, passed: bool, detail: Any = None) -> None:
    checks.append({"check": name, "passed": bool(passed), "detail": detail})


def verify_deck(
    deck_pptx: Path,
    before_pptx: Path | None = None,
    versions_dir: Path | None = None,
    diff_json: Path | None = None,
    changelog_json: Path | None = None,
    chart_manifest_path: Path | None = None,
    source_anchors_path: Path | None = None,
    input_dir: Path | None = None,
    input_hashes_path: Path | None = None,
    case_json_path: Path | None = None,
    result_json_path: Path | None = None,
    expected_untouched_ids: list[str] | None = None,
) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    out_dir = deck_pptx.parent
    vdir = versions_dir or (out_dir / "versions")
    manifest_path = vdir / "manifest.json"
    manifest = safe_read_json(manifest_path) if manifest_path.exists() else None

    # 1. 输入不可变性
    if input_dir and input_hashes_path and input_hashes_path.exists():
        expected = safe_read_json(input_hashes_path)
        if "input_hashes" in expected:
            expected = expected["input_hashes"]
        bad_inputs: list[str] = []
        for rel, exp_sha in expected.items():
            fp = input_dir / rel
            if not fp.exists() or sha256_file(fp) != exp_sha:
                bad_inputs.append(rel)
        _add_check(checks, "input_immutability", len(bad_inputs) == 0, {"modified_or_missing": bad_inputs})

    # 2. ZIP / XML / rels / Content_Types 完整性
    integrity_errs = validate_pptx_integrity(deck_pptx)
    _add_check(checks, "pptx_integrity", len(integrity_errs) == 0, {"errors": integrity_errs})
    if integrity_errs:
        report = {
            "passed": False,
            "deck_file": deck_pptx.name,
            "checks": checks,
            "verified_at": utc_now_iso(),
        }
        return report

    parsed_after = parse_pptx(deck_pptx)

    # 定位基准版本与目标 slide_id 集合
    base_pptx = before_pptx
    if base_pptx is None and manifest:
        cand = vdir / manifest.get("base_version", "v000") / "deck.pptx"
        if cand.exists():
            base_pptx = cand

    target_ids: set[str] = set()
    deleted_ids: set[str] = set()
    if manifest:
        for v in manifest.get("versions", []):
            if v.get("action") == "edit":
                target_ids.update(str(x) for x in v.get("target_slide_ids", []))
                for s in v.get("op_summaries", []):
                    if s.get("op") == "delete_slide" and s.get("deleted_slide_id"):
                        deleted_ids.add(str(s["deleted_slide_id"]))
        # 若当前版本是 rollback，回退目标之后未保留的编辑不计为违规，按目标版本自身核对
        cur_v = next((v for v in manifest.get("versions", []) if v["version_id"] == manifest.get("current_version")), None)
        if cur_v and cur_v.get("action") == "rollback":
            rb_to = cur_v.get("rollback_to")
            if rb_to == manifest.get("base_version", "v000"):
                target_ids = set()
                deleted_ids = set()
    if expected_untouched_ids:
        target_ids -= set(str(x) for x in expected_untouched_ids)

    # 3 & 4 & 5 & 6. 与基准版本对比：母版、非目标页、数字取整、引用丢失
    if base_pptx and base_pptx.exists():
        diff, _ = build_diff(base_pptx, deck_pptx, target_slide_ids=target_ids, version_manifest=manifest)
        _add_check(
            checks,
            "master_theme_protection",
            diff["master_theme_untouched"],
            {"changed_protected_parts": diff["master_theme_changes"]},
        )
        # 若明确传入 expected_untouched_ids，额外硬核查这些 slide_id
        explicit_violations = []
        if expected_untouched_ids:
            for sd in diff["slides"]:
                if sd["slide_id"] in {str(x) for x in expected_untouched_ids}:
                    if not sd["xml_raw_unchanged"] or not sd["notes_raw_unchanged"]:
                        explicit_violations.append(sd["slide_id"])
        untouched_ok = len(diff["untouched_violations"]) == 0 and len(explicit_violations) == 0
        _add_check(
            checks,
            "untouched_slides_protection",
            untouched_ok,
            {
                "violations": diff["untouched_violations"],
                "explicit_untouched_violations": explicit_violations,
            },
        )
        rounding_hits = []
        semantic_drifts = []
        for nw in diff["numeric_warnings"]:
            for sr in nw.get("suspected_rounding", []):
                rounding_hits.append({"slide_id": nw["slide_id"], **sr})
            for ev in nw.get("drifts", []):
                if ev.get("kind") in ("magnitude_shift", "unit_scale_shift", "sign_flip", "pvalue_threshold_shift", "qualifier_dropped"):
                    semantic_drifts.append({"slide_id": nw["slide_id"], **ev})
        _add_check(
            checks,
            "no_suspected_numeric_rounding",
            len(rounding_hits) == 0,
            {"suspected_rounding": rounding_hits},
        )
        _add_check(
            checks,
            "no_semantic_numeric_or_qualifier_drift",
            len(semantic_drifts) == 0,
            {"drifts": semantic_drifts},
        )

        # 引用编号完整性（大小写与空白规范化比对，避免误杀；忽略明确删除页）
        pb = parse_pptx(base_pptx)
        kept_before_cits: Counter[str] = Counter()
        for sl in pb["slides"]:
            if sl["slide_id"] in deleted_ids:
                continue
            kept_before_cits.update(normalize_token_key(c) for c in sl["citations"])
        after_cits: Counter[str] = Counter()
        for sl in parsed_after["slides"]:
            after_cits.update(normalize_token_key(c) for c in sl["citations"])
        missing_cits = sorted((kept_before_cits - after_cits).elements())
        _add_check(
            checks,
            "citation_integrity",
            len(missing_cits) == 0,
            {"missing_citations": missing_cits},
        )
    else:
        _add_check(checks, "master_theme_protection", True, {"note": "未提供基准版本，跳过哈希对比"})

    # 5b. 源材料数值锚点一致性（空白规范化比对，消除 `12.5ms` vs `12.5 ms` 误报）
    if source_anchors_path and source_anchors_path.exists():
        all_deck_text = "\n".join(s["text"] + "\n" + s["notes_text"] for s in parsed_after["slides"])
        all_norm = normalize_token_key(all_deck_text)
        anchors = safe_read_json(source_anchors_path)
        req_tokens = [str(x) for x in anchors.get("required_tokens", [])]
        missing_tokens = [tok for tok in req_tokens if normalize_token_key(tok) not in all_norm]
        forbidden = [str(x) for x in anchors.get("forbidden_values", [])]
        hit_forbidden = [tok for tok in forbidden if normalize_token_key(tok) in all_norm]
        _add_check(
            checks,
            "source_numeric_anchors",
            len(missing_tokens) == 0 and len(hit_forbidden) == 0,
            {"missing_required_tokens": missing_tokens, "hit_forbidden_values": hit_forbidden},
        )

    # 7. 图表策略合规性（防臆造重绘 / 防占位空图）
    cm_p = chart_manifest_path or (out_dir / "chart_manifest.json")
    if cm_p.exists():
        cm = safe_read_json(cm_p)
        base_cm_p = vdir / (manifest.get("base_version", "v000") if manifest else "v000") / "chart_manifest.json"
        base_policies: dict[str, str] = {}
        if base_cm_p.exists():
            bcm = safe_read_json(base_cm_p)
            base_policies = {str(c["chart_id"]): str(c["chart_policy"]) for c in bcm.get("charts", [])}

        chart_errs: list[str] = []
        actual_charts_by_part = {
            c["path"]: c for s in parsed_after["slides"] for c in s["charts"] if c.get("path")
        }
        for ch in cm.get("charts", []):
            cid = str(ch.get("chart_id"))
            pol = str(ch.get("chart_policy"))
            if pol not in ("redraw_from_data", "cite_original_only"):
                chart_errs.append(f"{cid}: 非法 chart_policy={pol}")
                continue
            if pol == "cite_original_only":
                if ch.get("chart_part") and ch["chart_part"] in actual_charts_by_part:
                    chart_errs.append(f"{cid}: cite_original_only 不应包含重绘图表部件 {ch['chart_part']}")
                if ch.get("synthetic_curve") or ch.get("fabricated_data"):
                    chart_errs.append(f"{cid}: cite_original_only 标记含臆造曲线数据")
            else:
                if not ch.get("source_data"):
                    chart_errs.append(f"{cid}: redraw_from_data 缺少真实 source_data 绑定")
                if base_policies.get(cid) == "cite_original_only" and not ch.get("source_data"):
                    chart_errs.append(f"{cid}: 严禁将原 cite_original_only 无源数据改为 redraw_from_data")
                if base_policies.get(cid) == "cite_original_only" and ch.get("upgraded_from_bitmap_without_data"):
                    chart_errs.append(f"{cid}: 违规将位图无数据臆造重绘")
                c_part = ch.get("chart_part")
                if c_part:
                    info = actual_charts_by_part.get(c_part)
                    if not info or info.get("point_count", 0) <= 0:
                        chart_errs.append(f"{cid}: 图表部件 {c_part} 缺失或数据点为 0（疑似空占位图）")
        _add_check(checks, "chart_policy_compliance", len(chart_errs) == 0, {"errors": chart_errs})

    # 8. versions/ 快照与 slide_diff / change_log 一致性
    if manifest is not None:
        v_errs: list[str] = []
        for v in manifest.get("versions", []):
            vp = vdir / str(v["deck_file"])
            if not vp.exists():
                v_errs.append(f"快照缺失: {v['deck_file']}")
            elif sha256_file(vp) != v.get("deck_sha256"):
                v_errs.append(f"快照 SHA-256 不匹配: {v['version_id']}")
        _add_check(checks, "versions_snapshots_integrity", len(v_errs) == 0, {"errors": v_errs})

    d_p = diff_json or (out_dir / "slide_diff.json")
    c_p = changelog_json or (out_dir / "change_log.json")
    if d_p.exists() and c_p.exists():
        d_doc = safe_read_json(d_p)
        c_doc = safe_read_json(c_p)
        dc_errs: list[str] = []
        if d_doc.get("after_sha256") != parsed_after["file_sha256"]:
            dc_errs.append("slide_diff.json after_sha256 与当前 .pptx 不一致")
        if c_doc.get("after_sha256") != parsed_after["file_sha256"]:
            dc_errs.append("change_log.json after_sha256 与当前 .pptx 不一致")
        if not d_doc.get("untouched_verified", False):
            dc_errs.append("slide_diff.json 报告 untouched_verified=false")
        if not d_doc.get("master_theme_untouched", False):
            dc_errs.append("slide_diff.json 报告 master_theme_untouched=false")
        _add_check(checks, "diff_and_changelog_consistency", len(dc_errs) == 0, {"errors": dc_errs})

    # 9. result.json 契约校验
    if result_json_path:
        r_errs: list[str] = []
        if not result_json_path.exists():
            r_errs.append("result.json 不存在")
        else:
            res_doc = safe_read_json(result_json_path)
            for req_k in ("case_id", "status", "sources", "uncertainty", "change_records"):
                if req_k not in res_doc:
                    r_errs.append(f"result.json 缺少基础键: {req_k}")
            if case_json_path and case_json_path.exists():
                case_doc = safe_read_json(case_json_path)
                exp_cid = str(case_doc.get("case_id") or case_doc.get("id") or "")
                if exp_cid and str(res_doc.get("case_id")) != exp_cid:
                    r_errs.append(f"case_id 不一致: 期望 {exp_cid}, 实际 {res_doc.get('case_id')}")
                for k in extract_contract_keys(case_doc):
                    if k not in res_doc:
                        r_errs.append(f"result.json 缺少 output_contract 键: {k}")
        _add_check(checks, "result_json_contract", len(r_errs) == 0, {"errors": r_errs})

    all_passed = all(c["passed"] for c in checks)
    return {
        "passed": all_passed,
        "deck_file": deck_pptx.name,
        "deck_sha256": parsed_after["file_sha256"],
        "slide_count": parsed_after["slide_count"],
        "checks_total": len(checks),
        "checks_passed": sum(1 for c in checks if c["passed"]),
        "checks_failed": sum(1 for c in checks if not c["passed"]),
        "checks": checks,
        "verified_at": utc_now_iso(),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="独立核验学术 PPT 编辑结果（失败返回退出码 1）")
    ap.add_argument("--deck", required=True, help="待核验 .pptx 路径")
    ap.add_argument("--before", default=None, help="基准 .pptx 路径")
    ap.add_argument("--versions-dir", default=None, help="versions/ 目录路径")
    ap.add_argument("--diff-json", default=None, help="slide_diff.json 路径")
    ap.add_argument("--changelog-json", default=None, help="change_log.json 路径")
    ap.add_argument("--chart-manifest", default=None, help="chart_manifest.json 路径")
    ap.add_argument("--source-anchors", default=None, help="源数值锚点 JSON 路径")
    ap.add_argument("--input-dir", default=None, help="/input 目录路径")
    ap.add_argument("--input-hashes", default=None, help="输入 SHA-256 记录 JSON 路径")
    ap.add_argument("--case-json", default=None, help="case.json 路径")
    ap.add_argument("--result-json", default=None, help="result.json 路径")
    ap.add_argument("--expected-untouched", default="", help="逗号分隔的必须零变更 slide_id 列表")
    ap.add_argument("--out", default=None, help="verification_report.json 输出路径")
    args = ap.parse_args()

    untouched = [x.strip() for x in args.expected_untouched.split(",") if x.strip()]
    report = verify_deck(
        deck_pptx=Path(args.deck),
        before_pptx=Path(args.before) if args.before else None,
        versions_dir=Path(args.versions_dir) if args.versions_dir else None,
        diff_json=Path(args.diff_json) if args.diff_json else None,
        changelog_json=Path(args.changelog_json) if args.changelog_json else None,
        chart_manifest_path=Path(args.chart_manifest) if args.chart_manifest else None,
        source_anchors_path=Path(args.source_anchors) if args.source_anchors else None,
        input_dir=Path(args.input_dir) if args.input_dir else None,
        input_hashes_path=Path(args.input_hashes) if args.input_hashes else None,
        case_json_path=Path(args.case_json) if args.case_json else None,
        result_json_path=Path(args.result_json) if args.result_json else None,
        expected_untouched_ids=untouched or None,
    )
    out_p = Path(args.out) if args.out else (Path(args.deck).parent / "verification_report.json")
    atomic_write_json(out_p, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
