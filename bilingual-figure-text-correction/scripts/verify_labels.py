#!/usr/bin/env python3
"""独立核验脚本：不轻信汇总报告，直接从输入/产物重算校验并拦截一切篡改、串语言、漏符号与越界。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from audit_labels import _normalize_for_verbatim, check_language_policy
from text_common import (
    atomic_write_json,
    canonical_svg_nontext_hash,
    compare_scientific_tokens,
    extract_output_contract_keys,
    extract_svg_text_nodes,
    has_cjk,
    normalize_nfc,
    read_image_info,
    read_json_auto,
    read_text_auto,
    verify_input_hashes,
)


def _check_result_contract(
    case_data: Dict[str, Any],
    result_data: Dict[str, Any],
    target_language: str,
) -> Tuple[bool, List[str]]:
    errors: List[str] = []
    expected_cid = case_data.get("case_id", case_data.get("id"))
    if expected_cid is not None and result_data.get("case_id") != expected_cid:
        errors.append(f"case_id_mismatch:expected={expected_cid},got={result_data.get('case_id')}")
    if "case_id" not in result_data or not result_data.get("case_id"):
        errors.append("missing_case_id")

    field_keys, _ = extract_output_contract_keys(case_data)
    for key in field_keys:
        if key not in result_data:
            errors.append(f"missing_output_contract_key:{key}")

    # 不允许交付未要求的额外语言版本
    gen_langs = result_data.get("generated_languages") or []
    if isinstance(gen_langs, list) and target_language in ("en", "zh", "bilingual"):
        extra_langs = [lg for lg in gen_langs if lg and lg != target_language]
        if extra_langs:
            errors.append(f"unrequested_extra_languages_generated:{extra_langs}")

    return (len(errors) == 0), errors


def _load_observed(
    plan: Dict[str, Any],
    edited_svg: Optional[Path],
    observed_json: Optional[Path],
) -> Dict[str, str]:
    obs: Dict[str, str] = {}
    if edited_svg and edited_svg.is_file():
        svg_text, _, _ = read_text_auto(edited_svg)
        nodes = extract_svg_text_nodes(svg_text)
        for lbl in plan.get("labels", []):
            lid = lbl["id"]
            svg_id = lbl.get("svg_id") or ""
            for n in nodes:
                if n["id"] and n["id"] in (lid, svg_id):
                    obs[lid] = n["text"]
                    break
        for lbl in plan.get("labels", []):
            lid = lbl["id"]
            if lid in obs:
                continue
            tgt_norm = _normalize_for_verbatim(lbl.get("target_text") or "")
            if tgt_norm:
                hits = [n for n in nodes if _normalize_for_verbatim(n["text"]) == tgt_norm]
                if len(hits) == 1:
                    obs[lid] = hits[0]["text"]

    if observed_json and observed_json.is_file():
        data, _, _ = read_json_auto(observed_json)
        items = data.get("labels", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
        if isinstance(data, dict) and not items and all(isinstance(v, str) for v in data.values()):
            for k, v in data.items():
                obs[str(k)] = normalize_nfc(v)
        else:
            for row in items:
                if isinstance(row, dict) and row.get("id") is not None:
                    val = row.get("observed_text")
                    if val is None:
                        val = row.get("actual_text") or row.get("text")
                    if val is not None:
                        obs[str(row["id"])] = normalize_nfc(str(val))
    return obs


def _verify_raster_outside_diff(
    source_image: Path,
    edited_image: Path,
    layout: Dict[str, Any],
) -> Dict[str, Any]:
    try:
        from PIL import Image
    except ImportError:
        return {"checked": False, "reason": "PIL_UNAVAILABLE"}

    orig = Image.open(source_image).convert("RGBA")
    edit = Image.open(edited_image).convert("RGBA")
    if orig.size != edit.size:
        return {"checked": True, "ok": False, "reason": f"dimension_mismatch:{orig.size}!={edit.size}"}

    w, h = orig.size
    boxes = []
    for li in layout.get("labels", []):
        for key in ("original_bbox", "bbox"):
            b = li.get(key)
            if isinstance(b, list) and len(b) == 4:
                x, y, bw, bh = (int(round(float(v))) for v in b)
                boxes.append((max(0, x - 2), max(0, y - 2), min(w, x + bw + 2), min(h, y + bh + 2)))
    opx = orig.load()
    epx = edit.load()
    outside_changed = 0
    for y in range(h):
        for x in range(w):
            if any(x1 <= x <= x2 and y1 <= y <= y2 for (x1, y1, x2, y2) in boxes):
                continue
            if opx[x, y] != epx[x, y]:
                outside_changed += 1
    return {"checked": True, "ok": outside_changed == 0, "outside_changed_pixels": outside_changed}


def run_verification(
    input_dir: Optional[Path],
    manifest_path: Optional[Path],
    case_json: Optional[Path],
    plan_path: Path,
    layout_path: Path,
    audit_path: Optional[Path],
    result_path: Path,
    source_svg: Optional[Path],
    edited_svg: Optional[Path],
    source_image: Optional[Path],
    edited_image: Optional[Path],
    observed_json: Optional[Path],
    strict_visual: bool = False,
    strict_raster_diff: bool = False,
) -> Dict[str, Any]:
    checks: Dict[str, Dict[str, Any]] = {}
    failed_checks: List[str] = []
    pending_checks: List[str] = []

    def _record(name: str, ok: bool, detail: Any, pending: bool = False) -> None:
        checks[name] = {"status": "PENDING" if pending else ("PASS" if ok else "FAIL"), "detail": detail}
        if pending:
            pending_checks.append(name)
        elif not ok:
            failed_checks.append(name)

    plan, _, _ = read_json_auto(plan_path)
    layout, _, _ = read_json_auto(layout_path)
    case_data: Dict[str, Any] = {}
    if case_json and case_json.is_file():
        case_data, _, _ = read_json_auto(case_json)
    result_data, _, _ = read_json_auto(result_path)
    target_lang = plan.get("target_language", "unspecified")

    # 1. 输入不可变 SHA-256
    if input_dir and manifest_path and manifest_path.is_file():
        manifest, _, _ = read_json_auto(manifest_path)
        hash_res = verify_input_hashes(input_dir, manifest)
        _record("input_immutability_sha256", hash_res["ok"], hash_res)
    else:
        _record("input_immutability_sha256", False, {"error": "manifest_or_input_dir_missing"})

    # 2. result.json 契约与诚实性
    if case_data:
        oc_ok, oc_errs = _check_result_contract(case_data, result_data, target_lang)
    else:
        oc_ok = bool(result_data.get("case_id"))
        oc_errs = [] if oc_ok else ["missing_case_id"]
    _record("result_json_contract", oc_ok, {"errors": oc_errs})

    # 3. 术语表完整性（严禁遗漏映射后擅自臆造）
    unmapped = plan.get("unmapped_label_ids") or []
    miss_req = plan.get("missing_required_glossary_terms") or []
    glossary_ok = not unmapped and not miss_req
    _record(
        "glossary_completeness",
        glossary_ok,
        {"unmapped_label_ids": unmapped, "missing_required_terms": miss_req},
    )

    # 4. 计划级语言政策（防中文提问误改英文图稿）
    plan_lang_errs: List[str] = []
    if target_lang == "en":
        for lbl in plan.get("labels", []):
            if has_cjk(lbl.get("target_text") or ""):
                plan_lang_errs.append(f"{lbl['id']}:cjk_in_en_plan")
    plan_lang_errs.extend(plan.get("language_violations_in_plan") or [])
    _record("plan_language_policy", len(plan_lang_errs) == 0, {"target_language": target_lang, "errors": plan_lang_errs})

    # 5. 逐标签实测文本：语言一致 + 逐字准确 + 科学 token 零遗漏零改写
    obs_map = _load_observed(plan, edited_svg, observed_json)
    verbatim_errs: List[str] = []
    token_errs: List[Dict[str, Any]] = []
    lang_errs: List[str] = []
    qualifier_errs: List[str] = []
    missing_obs_ids: List[str] = []

    for lbl in plan.get("labels", []):
        lid = lbl["id"]
        tgt = lbl.get("target_text") or ""
        src = lbl.get("source_text") or ""
        if not tgt:
            verbatim_errs.append(f"{lid}:empty_target_text")
            continue

        # 源->目标层面，若非刻意修正，禁止悄悄删掉科学限定语
        if not lbl.get("intended_correction") and src:
            st_cmp = compare_scientific_tokens(src, tgt)
            miss_q = st_cmp["diffs"].get("qualifiers", {}).get("missing", [])
            if miss_q:
                qualifier_errs.append(f"{lid}:dropped_qualifiers_in_target:{miss_q}")

        if lid not in obs_map:
            missing_obs_ids.append(lid)
            continue

        obs = obs_map[lid]
        lok, _, lreason = check_language_policy(target_lang, obs, bool(lbl.get("bilingual_mode")))
        if not lok:
            lang_errs.append(f"{lid}:{lreason}")

        if _normalize_for_verbatim(tgt) != _normalize_for_verbatim(obs):
            verbatim_errs.append(f"{lid}:expected={tgt!r},got={obs!r}")

        tcmp = compare_scientific_tokens(tgt, obs)
        if not tcmp["ok"]:
            token_errs.append({"id": lid, "diffs": tcmp["diffs"]})

    has_any_missing_obs = len(missing_obs_ids) > 0
    _record(
        "observed_language_strictness",
        len(lang_errs) == 0 and not (strict_visual and has_any_missing_obs),
        {"errors": lang_errs, "missing_observed_ids": missing_obs_ids},
        pending=(has_any_missing_obs and not strict_visual and not lang_errs),
    )
    _record(
        "observed_verbatim_match",
        len(verbatim_errs) == 0 and not (strict_visual and has_any_missing_obs),
        {"errors": verbatim_errs, "missing_observed_ids": missing_obs_ids},
        pending=(has_any_missing_obs and not strict_visual and not verbatim_errs),
    )
    _record(
        "scientific_tokens_preservation",
        len(token_errs) == 0 and len(qualifier_errs) == 0 and not (strict_visual and has_any_missing_obs),
        {"token_diffs": token_errs, "qualifier_drops_in_plan": qualifier_errs, "missing_observed_ids": missing_obs_ids},
        pending=(has_any_missing_obs and not strict_visual and not token_errs and not qualifier_errs),
    )

    # 6. 非目标图形零改动（独立重算 SHA-256！）
    if source_svg and edited_svg and source_svg.is_file() and edited_svg.is_file():
        h_before = canonical_svg_nontext_hash(read_text_auto(source_svg)[0])
        h_after = canonical_svg_nontext_hash(read_text_auto(edited_svg)[0])
        _record(
            "non_target_svg_integrity",
            h_before == h_after,
            {"hash_before": h_before, "hash_after": h_after},
        )
    elif source_image and edited_image and source_image.is_file() and edited_image.is_file():
        rdiff = _verify_raster_outside_diff(source_image, edited_image, layout)
        if not rdiff.get("checked"):
            _record("non_target_raster_integrity", not strict_raster_diff, rdiff, pending=not strict_raster_diff)
        else:
            ok_r = bool(rdiff["ok"]) or not strict_raster_diff
            _record("non_target_raster_integrity", ok_r, rdiff)
    else:
        _record("non_target_integrity", not strict_visual, {"detail": "no_figure_pair_provided"}, pending=not strict_visual)

    # 7. 排版质量硬门禁（无重叠、无保护区遮挡、无越界、无溢出、字号下限）
    coll_n = int(layout.get("collision_count", 0))
    prot_n = int(layout.get("protected_overlap_count", 0))
    oob_n = int(layout.get("out_of_bounds_count", 0))
    ovf_n = int(layout.get("overflow_count", 0))
    min_fs_floor = float((layout.get("parameters") or {}).get("min_font_size", 0.0))
    below_floor = [
        li["id"] for li in layout.get("labels", [])
        if li.get("font_size") is not None and float(li["font_size"]) < min_fs_floor - 1e-6
    ]
    layout_ok = (coll_n == 0 and prot_n == 0 and oob_n == 0 and ovf_n == 0 and not below_floor)
    _record(
        "typography_and_collision_gate",
        layout_ok,
        {
            "collision_count": coll_n,
            "protected_overlap_count": prot_n,
            "out_of_bounds_count": oob_n,
            "overflow_count": ovf_n,
            "below_min_font_floor": below_floor,
        },
    )

    # 8. 产物非空存在性检查
    artifact_errs: List[str] = []
    if audit_path is not None:
        if not audit_path.is_file() or audit_path.stat().st_size == 0:
            artifact_errs.append(f"missing_or_empty_audit:{audit_path.name}")
    if edited_svg is not None:
        if not edited_svg.is_file() or edited_svg.stat().st_size == 0:
            artifact_errs.append(f"missing_or_empty_svg:{edited_svg.name}")
    if edited_image is not None:
        if not edited_image.is_file() or edited_image.stat().st_size == 0:
            artifact_errs.append(f"missing_or_empty_image:{edited_image.name}")
        else:
            info = read_image_info(edited_image)
            if not info.get("width") or not info.get("height"):
                artifact_errs.append(f"unreadable_image_metadata:{edited_image.name}")
    _record("output_artifacts_non_empty", len(artifact_errs) == 0, {"errors": artifact_errs})

    # 9. result.json 诚实性：存在失败或待视觉回读时，禁止虚假宣称 PASS/completed
    claimed_status = str(result_data.get("status") or "").lower()
    dishonest = False
    if failed_checks and claimed_status in ("completed", "success", "pass", "passed"):
        dishonest = True
    if pending_checks and str(result_data.get("verification_status") or "").lower() == "pass":
        dishonest = True
    _record(
        "honest_status_reporting",
        not dishonest,
        {"claimed_status": claimed_status, "failed_checks": failed_checks, "pending_checks": pending_checks},
    )

    if failed_checks:
        overall = "FAIL"
        exit_code = 1
    elif pending_checks:
        overall = "NEEDS_VISUAL_CHECK"
        exit_code = 2 if strict_visual else 0
    else:
        overall = "PASS"
        exit_code = 0

    report = {
        "case_id": plan.get("case_id"),
        "target_language": target_lang,
        "overall_status": overall,
        "exit_code": exit_code,
        "failed_checks": failed_checks,
        "pending_checks": pending_checks,
        "checks": checks,
    }
    return report


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="独立核验科研图稿文字修正与中英双语排版结果")
    parser.add_argument("--input-dir", type=Path, default=None)
    parser.add_argument("--manifest", type=Path, default=None)
    parser.add_argument("--case-json", type=Path, default=None)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--layout", type=Path, required=True)
    parser.add_argument("--audit", type=Path, default=None)
    parser.add_argument("--result-json", type=Path, required=True)
    parser.add_argument("--source-svg", type=Path, default=None)
    parser.add_argument("--edited-svg", type=Path, default=None)
    parser.add_argument("--source-image", type=Path, default=None)
    parser.add_argument("--edited-image", type=Path, default=None)
    parser.add_argument("--observed-json", type=Path, default=None)
    parser.add_argument("--strict-visual", action="store_true", help="缺少实测视觉回读时视为失败并返回非 0")
    parser.add_argument("--strict-raster-diff", action="store_true", help="位图目标框外像素变化视为失败")
    parser.add_argument("--out", type=Path, default=Path("/app/output/verification_report.json"))
    args = parser.parse_args(argv)

    report = run_verification(
        input_dir=args.input_dir,
        manifest_path=args.manifest,
        case_json=args.case_json,
        plan_path=args.plan,
        layout_path=args.layout,
        audit_path=args.audit,
        result_path=args.result_json,
        source_svg=args.source_svg,
        edited_svg=args.edited_svg,
        source_image=args.source_image,
        edited_image=args.edited_image,
        observed_json=args.observed_json,
        strict_visual=args.strict_visual,
        strict_raster_diff=args.strict_raster_diff,
    )
    atomic_write_json(args.out, report)
    print(json.dumps({"overall_status": report["overall_status"], "failed_checks": report["failed_checks"], "pending_checks": report["pending_checks"]}, ensure_ascii=False))
    return int(report["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
