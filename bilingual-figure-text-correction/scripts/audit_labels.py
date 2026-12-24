#!/usr/bin/env python3
"""逐条标签核对表生成器：输出 label_audit.{json,md,csv}。"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from text_common import (
    atomic_write_json,
    atomic_write_text,
    collapse_ws,
    compare_scientific_tokens,
    detect_text_language,
    extract_svg_text_nodes,
    has_cjk,
    normalize_nfc,
    read_json_auto,
    read_text_auto,
    strip_markup_tags,
)


def _normalize_for_verbatim(text: str) -> str:
    """仅折叠换行/连续空白并统一 micro 码位与等效上下标标记，严禁抹掉任何语义差异。"""
    s = normalize_nfc(text or "")
    s = s.replace("\u03bc", "\u00b5").replace("℃", "°C")
    # 将 Unicode 上下标与 <sup>/<sub> 转为一致表达以兼容 SVG tspan 渲染
    sup_rev = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻", "0123456789+-")
    sub_rev = str.maketrans("₀₁₂₃₄₅₆₇₈₉₊₋", "0123456789+-")
    s = re.sub(r"[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]+", lambda m: f"<sup>{m.group(0).translate(sup_rev).replace('-', '−')}</sup>", s)
    s = re.sub(r"[₀₁₂₃₄₅₆₇₈₉₊₋]+", lambda m: f"<sub>{m.group(0).translate(sub_rev).replace('-', '−')}</sub>", s)
    s = re.sub(r"<\s*sup\s*>(.*?)<\s*/\s*sup\s*>", lambda m: f"<sup>{m.group(1).replace('-', '−')}</sup>", s, flags=re.I)
    s = re.sub(r"<\s*sub\s*>(.*?)<\s*/\s*sub\s*>", lambda m: f"<sub>{m.group(1).replace('-', '−')}</sub>", s, flags=re.I)
    return collapse_ws(s)


def _load_observed_map(
    plan: Dict[str, Any],
    edited_svg: Optional[Path],
    observed_json: Optional[Path],
) -> Tuple[Dict[str, str], str]:
    """收集实测标签文本（优先使用 observed_json，其次直接解析 edited_svg）。"""
    obs: Dict[str, str] = {}
    source_kind = "none"

    if edited_svg and edited_svg.is_file():
        svg_text, _, _ = read_text_auto(edited_svg)
        nodes = extract_svg_text_nodes(svg_text)
        source_kind = "edited_svg"
        for lbl in plan.get("labels", []):
            lid = lbl["id"]
            svg_id = lbl.get("svg_id") or ""
            for n in nodes:
                if n["id"] and n["id"] in (lid, svg_id):
                    obs[lid] = n["text"]
                    break
        # 若仍有未按 id 命中的标签，尝试匹配 exact target text（仅唯一匹配）
        for lbl in plan.get("labels", []):
            lid = lbl["id"]
            if lid in obs:
                continue
            tgt_norm = _normalize_for_verbatim(lbl.get("target_text") or "")
            if not tgt_norm:
                continue
            matches = [n for n in nodes if _normalize_for_verbatim(n["text"]) == tgt_norm]
            if len(matches) == 1:
                obs[lid] = matches[0]["text"]

    if observed_json and observed_json.is_file():
        data, _, _ = read_json_auto(observed_json)
        source_kind = "observed_json" if source_kind == "none" else f"{source_kind}+observed_json"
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

    return obs, source_kind


def check_language_policy(target_lang: str, text: str, is_bilingual_expected: bool) -> Tuple[bool, str, str]:
    """返回 (ok, detected_lang, reason)。"""
    if not text:
        return False, "unknown", "empty_text"
    det = detect_text_language(text)
    if target_lang == "en":
        if has_cjk(text):
            return False, det, "unexpected_cjk_in_en_target"
        return True, det, "ok"
    if target_lang == "zh":
        # 纯数字/单位/化学式允许 neutral；若有长英文散文则提示
        if det == "en":
            return False, det, "unexpected_untranslated_en_in_zh_target"
        return True, det, "ok"
    if target_lang == "bilingual":
        if is_bilingual_expected and det != "bilingual":
            return False, det, f"expected_bilingual_got_{det}"
        return True, det, "ok"
    return True, det, "language_unspecified"


def _subcheck_status(diffs: Dict[str, Any], keys: List[str], has_obs: bool) -> str:
    if not has_obs:
        return "PENDING"
    for k in keys:
        if k in diffs:
            return "FAIL"
    return "PASS"


def build_audit(
    plan: Dict[str, Any],
    layout: Dict[str, Any],
    edit_report: Optional[Dict[str, Any]],
    edited_svg: Optional[Path],
    observed_json: Optional[Path],
) -> Dict[str, Any]:
    target_lang = plan.get("target_language", "unspecified")
    layout_map = {item["id"]: item for item in layout.get("labels", [])}
    obs_map, obs_source = _load_observed_map(plan, edited_svg, observed_json)

    svg_edit = (edit_report or {}).get("svg_edit") or {}
    if svg_edit:
        non_target_status = "PASS" if svg_edit.get("nontext_structure_unchanged") else "FAIL"
    else:
        r_ov = (edit_report or {}).get("raster_overlay") or {}
        if r_ov and "outside_bbox_changed_pixels" in r_ov:
            non_target_status = "PASS" if r_ov["outside_bbox_changed_pixels"] == 0 else "FAIL"
        else:
            non_target_status = "NEEDS_VISUAL_CHECK"

    rows: List[Dict[str, Any]] = []
    pass_n = fail_n = pending_n = 0

    for lbl in plan.get("labels", []):
        lid = lbl["id"]
        li = layout_map.get(lid, {})
        src = lbl.get("source_text") or ""
        tgt = lbl.get("target_text") or ""
        has_obs = lid in obs_map
        obs = obs_map.get(lid, "")
        issues: List[str] = []

        if lbl.get("resolution_status") == "UNMAPPED_GLOSSARY":
            issues.append("UNMAPPED_GLOSSARY")

        # 碰撞/溢出/越界状态
        collision_st = "FAIL" if li.get("in_collision") or li.get("overlaps_protected") else "PASS"
        overflow_st = "FAIL" if li.get("overflow") else "PASS"
        bounds_st = "FAIL" if li.get("out_of_bounds") else "PASS"
        if collision_st == "FAIL":
            issues.append("COLLISION_OR_PROTECTED_OVERLAP")
        if overflow_st == "FAIL":
            issues.append("TEXT_OVERFLOW")
        if bounds_st == "FAIL":
            issues.append("OUT_OF_BOUNDS")

        if has_obs and tgt:
            lang_ok, lang_det, lang_reason = check_language_policy(target_lang, obs, bool(lbl.get("bilingual_mode")))
            if not lang_ok:
                issues.append(f"LANGUAGE_MISMATCH:{lang_reason}")
            exact_ok = _normalize_for_verbatim(tgt) == _normalize_for_verbatim(obs)
            if not exact_ok:
                issues.append("VERBATIM_MISMATCH")
            tok_cmp = compare_scientific_tokens(tgt, obs)
            diffs = tok_cmp["diffs"]
            if not tok_cmp["ok"]:
                for dk, dv in diffs.items():
                    issues.append(f"TOKEN_DIFF_{dk.upper()}:miss={dv['missing']},extra={dv['extra']}")
            if not tok_cmp["minus_style_ok"]:
                issues.append("STYLE_WARN_MINUS_SIGN")
            num_st = _subcheck_status(diffs, ["numbers"], True)
            unit_st = _subcheck_status(diffs, ["units"], True)
            script_st = _subcheck_status(diffs, ["scripts"], True)
            sym_st = _subcheck_status(diffs, ["greek", "operators"], True)
            qual_st = _subcheck_status(diffs, ["qualifiers", "stat_clauses"], True)
        elif not tgt:
            lang_ok, lang_det = False, "unknown"
            exact_ok = False
            num_st = unit_st = script_st = sym_st = qual_st = "FAIL"
            issues.append("EMPTY_TARGET_TEXT")
        else:
            # 尚无实测回读（如位图未提供 observed_json），仍对 target_text 本身做预检查并诚实标记 PENDING
            lang_ok, lang_det, lang_reason = check_language_policy(target_lang, tgt, bool(lbl.get("bilingual_mode")))
            if not lang_ok:
                issues.append(f"PLAN_LANGUAGE_MISMATCH:{lang_reason}")
            exact_ok = None
            num_st = unit_st = script_st = sym_st = qual_st = "PENDING"
            issues.append("MISSING_OBSERVED_READBACK")

        if any(
            x.startswith(("UNMAPPED_GLOSSARY", "LANGUAGE_MISMATCH", "PLAN_LANGUAGE_MISMATCH", "VERBATIM_MISMATCH", "TOKEN_DIFF_", "EMPTY_TARGET_TEXT", "COLLISION_", "TEXT_OVERFLOW", "OUT_OF_BOUNDS"))
            for x in issues
        ) or non_target_status == "FAIL":
            row_status = "FAIL"
            fail_n += 1
        elif not has_obs or non_target_status == "NEEDS_VISUAL_CHECK":
            row_status = "NEEDS_VISUAL_CHECK"
            pending_n += 1
        else:
            row_status = "PASS"
            pass_n += 1

        rows.append(
            {
                "id": lid,
                "location": lbl.get("location", ""),
                "language_target": target_lang,
                "language_detected": lang_det,
                "language_match": "PASS" if lang_ok else "FAIL",
                "source_text": src,
                "target_text": tgt,
                "observed_text": obs if has_obs else "",
                "exact_match": "PASS" if exact_ok is True else ("FAIL" if exact_ok is False else "PENDING"),
                "numbers_check": num_st,
                "units_check": unit_st,
                "sub_super_check": script_st,
                "greek_symbols_check": sym_st,
                "qualifiers_check": qual_st,
                "collision_status": collision_st,
                "overflow_status": overflow_st,
                "bounds_status": bounds_st,
                "non_target_status": non_target_status,
                "status": row_status,
                "issues": issues,
            }
        )

    overall = "FAIL" if fail_n > 0 else ("NEEDS_VISUAL_CHECK" if pending_n > 0 else "PASS")
    return {
        "case_id": plan.get("case_id"),
        "target_language": target_lang,
        "observed_source": obs_source,
        "non_target_status": non_target_status,
        "summary": {
            "total": len(rows),
            "pass": pass_n,
            "fail": fail_n,
            "needs_visual_check": pending_n,
            "overall_status": overall,
        },
        "labels": rows,
    }


def _md_esc(s: str) -> str:
    return (s or "").replace("|", "\\|").replace("\r\n", " / ").replace("\n", " / ")


def render_audit_md(audit: Dict[str, Any]) -> str:
    sm = audit["summary"]
    lines = [
        f"# 标签核对表（`{audit['case_id']}`）",
        "",
        f"- **目标语言版本**：`{audit['target_language']}`",
        f"- **实测来源**：`{audit['observed_source']}`",
        f"- **非目标图形状态**：`{audit['non_target_status']}`",
        f"- **汇总**：共 {sm['total']} 条｜PASS `{sm['pass']}`｜FAIL `{sm['fail']}`｜NEEDS_VISUAL_CHECK `{sm['needs_visual_check']}`｜总状态 **`{sm['overall_status']}`**",
        "",
        "| ID | 位置 | 目标语言 | 源文本 | 目标准确文本 | 实测文本 | 逐字 | 数字 | 单位 | 上下标 | 希腊/符号 | 限定语 | 碰撞/溢出/越界 | 状态 | 问题 |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in audit["labels"]:
        layout_flag = f"{r['collision_status']}/{r['overflow_status']}/{r['bounds_status']}"
        obs_disp = _md_esc(r["observed_text"]) if r["observed_text"] else "（待回读）"
        issues_disp = "; ".join(r["issues"]) if r["issues"] else "-"
        lines.append(
            f"| {r['id']} | {_md_esc(r['location'])} | {r['language_target']}({r['language_detected']}) | "
            f"{_md_esc(r['source_text'])} | {_md_esc(r['target_text'])} | {obs_disp} | "
            f"{r['exact_match']} | {r['numbers_check']} | {r['units_check']} | {r['sub_super_check']} | "
            f"{r['greek_symbols_check']} | {r['qualifiers_check']} | {layout_flag} | **{r['status']}** | {_md_esc(issues_disp)} |"
        )
    lines.append("")
    return "\n".join(lines)


def render_audit_csv(audit: Dict[str, Any]) -> str:
    cols = [
        "id", "location", "language_target", "language_detected", "language_match",
        "source_text", "target_text", "observed_text", "exact_match",
        "numbers_check", "units_check", "sub_super_check", "greek_symbols_check", "qualifiers_check",
        "collision_status", "overflow_status", "bounds_status", "non_target_status", "status", "issues",
    ]
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n")
    writer.writeheader()
    for r in audit["labels"]:
        row = dict(r)
        row["issues"] = "; ".join(r["issues"])
        writer.writerow(row)
    return buf.getvalue()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="生成逐条标签核对表 label_audit.{json,md,csv}")
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--layout", type=Path, required=True)
    parser.add_argument("--edit-report", type=Path, default=None)
    parser.add_argument("--edited-svg", type=Path, default=None)
    parser.add_argument("--observed-json", type=Path, default=None)
    parser.add_argument("--out-dir", type=Path, default=Path("/app/output"))
    args = parser.parse_args(argv)

    plan, _, _ = read_json_auto(args.plan)
    layout, _, _ = read_json_auto(args.layout)
    edit_report = None
    if args.edit_report and args.edit_report.is_file():
        edit_report, _, _ = read_json_auto(args.edit_report)

    audit = build_audit(
        plan=plan,
        layout=layout,
        edit_report=edit_report,
        edited_svg=args.edited_svg,
        observed_json=args.observed_json,
    )
    args.out_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(args.out_dir / "label_audit.json", audit)
    atomic_write_text(args.out_dir / "label_audit.md", render_audit_md(audit), encoding="utf-8")
    atomic_write_text(args.out_dir / "label_audit.csv", render_audit_csv(audit), encoding="utf-8")
    print(json.dumps(audit["summary"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
