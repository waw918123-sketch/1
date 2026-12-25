#!/usr/bin/env python3
"""独立核验脚本：验证模板与输入不可变性、ZIP/XML/rels 合法性、逐页继承与合同键齐备。"""

from __future__ import annotations

import argparse
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from audit_consistency import audit_deck  # noqa: E402
from template_common import (  # noqa: E402
    extract_contract_keys,
    parse_rels,
    read_json,
    sha256_file,
    write_json,
)


def _check_zip_and_rels(pptx_path: Path) -> Dict[str, Any]:
    errors: List[str] = []
    xml_count = 0
    rels_checked = 0
    with zipfile.ZipFile(pptx_path, "r") as zf:
        bad = zf.testzip()
        if bad is not None:
            errors.append(f"ZIP CRC 损坏条目: {bad}")
            return {"ok": False, "errors": errors, "xml_count": 0, "rels_checked": 0}
        names = set(zf.namelist())
        for req in ("[Content_Types].xml", "ppt/presentation.xml", "ppt/_rels/presentation.xml.rels"):
            if req not in names:
                errors.append(f"缺少必需 OpenXML 部件: {req}")

        for name in sorted(names):
            if name.endswith(".xml") or name.endswith(".rels"):
                try:
                    ET.fromstring(zf.read(name))
                    xml_count += 1
                except ET.ParseError as exc:
                    errors.append(f"XML 解析失败: {name} ({exc})")

        # 检查所有非外部 .rels 目标真实存在
        for name in sorted(names):
            if not name.endswith(".rels"):
                continue
            if name == "_rels/.rels":
                base_part = ""
            else:
                parent_dir = name.rsplit("/_rels/", 1)[0]
                fname = name.rsplit("/_rels/", 1)[1][:-5]
                base_part = f"{parent_dir}/{fname}" if parent_dir else fname
            for rel in parse_rels(zf, base_part):
                rels_checked += 1
                if rel["external"]:
                    continue
                if rel["resolved"] not in names:
                    errors.append(f"关系悬空: {name} ({rel['id']}) -> {rel['resolved']}")
    return {
        "ok": len(errors) == 0,
        "xml_count": xml_count,
        "rels_checked": rels_checked,
        "errors": errors,
    }


def _check_result_contract(result_path: Path, case_json_path: Optional[Path]) -> Dict[str, Any]:
    if not result_path.is_file():
        return {"ok": False, "errors": [f"缺少 result.json: {result_path.name}"]}
    errors: List[str] = []
    res = read_json(result_path)
    if not isinstance(res, dict):
        return {"ok": False, "errors": ["result.json 顶层不是 JSON 对象"]}
    if not res.get("case_id") and case_json_path:
        errors.append("result.json 缺少 case_id")
    if case_json_path and case_json_path.is_file():
        case_data = read_json(case_json_path)
        if isinstance(case_data, dict):
            if "case_id" in case_data and res.get("case_id") != case_data["case_id"]:
                errors.append(f"case_id 不一致: {res.get('case_id')} != {case_data['case_id']}")
            keys = extract_contract_keys(case_data.get("output_contract"))
            missing = [k for k in keys if k not in res]
            if missing:
                errors.append(f"result.json 缺少 output_contract 必交键: {missing}")
    return {"ok": len(errors) == 0, "errors": errors, "status": res.get("status")}


def verify_adaptation(
    pptx_path: Path,
    template_path: Optional[Path] = None,
    manifest_path: Optional[Path] = None,
    deviation_path: Optional[Path] = None,
    render_report_path: Optional[Path] = None,
    case_json_path: Optional[Path] = None,
    result_json_path: Optional[Path] = None,
    input_manifest_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """执行独立端到端终检，不盲信上游摘要文件。"""
    checks: Dict[str, Any] = {}
    all_errors: List[str] = []
    all_warnings: List[str] = []
    extra_codes: List[str] = []

    if not pptx_path.is_file():
        return {
            "overall_status": "fail",
            "errors": [f"输出文件不存在: {pptx_path}"],
            "checks": {},
        }

    manifest = read_json(manifest_path) if manifest_path and manifest_path.is_file() else None

    # 1. ZIP/XML/rels 完整性
    zip_res = _check_zip_and_rels(pptx_path)
    checks["zip_xml_rels"] = zip_res
    all_errors.extend(zip_res["errors"])

    # 2. 模板文件不可变性（SHA-256）
    if template_path and template_path.is_file() and manifest and manifest.get("template_sha256"):
        cur_sha = sha256_file(template_path)
        exp_sha = manifest["template_sha256"]
        ok = cur_sha == exp_sha
        checks["template_file_immutable"] = {"ok": ok, "expected": exp_sha[:16], "actual": cur_sha[:16]}
        if not ok:
            extra_codes.append("TEMPLATE_MODIFIED")
            all_errors.append(f"输入模板文件 SHA-256 被改动: {cur_sha[:12]} != {exp_sha[:12]}")
    else:
        checks["template_file_immutable"] = {"ok": None, "note": "未提供基准 manifest 哈希或模板"}

    # 2b. 全部输入文件不可变性（来自 run_adapt.py 生成的 input_manifest.json）
    if input_manifest_path and input_manifest_path.is_file():
        im = read_json(input_manifest_path)
        base_dir = Path(im.get("input_dir", "")) if im.get("input_dir") else None
        changed: List[str] = []
        checked_n = 0
        for rec in im.get("files") or []:
            rel = rec.get("rel_path", "")
            exp_h = rec.get("sha256", "")
            fpath = (base_dir / rel) if base_dir else Path(rel)
            if not fpath.is_file():
                changed.append(f"MISSING:{rel}")
            elif sha256_file(fpath) != exp_h:
                changed.append(f"MODIFIED:{rel}")
            checked_n += 1
        checks["all_inputs_immutable"] = {"ok": len(changed) == 0, "checked": checked_n, "changed": changed}
        if changed:
            extra_codes.append("INPUT_MODIFIED")
            all_errors.append(f"输入目录文件发生篡改或缺失: {changed[:5]}")

    # 3. 独立重跑全册一致性与母版/主题哈希审计（仅在 XML 完好可解析时执行，避免 ParseError 崩溃）
    xml_parse_ok = not any(("XML 解析失败" in e or "ZIP CRC" in e or "缺少必需" in e) for e in zip_res["errors"])
    if xml_parse_ok:
        indep_audit = audit_deck(pptx_path, template_path=template_path, manifest=manifest)
        audit_errors = [f for f in indep_audit["findings"] if f["severity"] == "error"]
        checks["independent_audit"] = {
            "ok": len(audit_errors) == 0,
            "slide_count": indep_audit["slide_count"],
            "template_parts_intact": indep_audit["template_hash_check"]["intact"],
            "all_layouts_inherited": indep_audit["all_layouts_inherited"],
            "error_count": len(audit_errors),
            "warning_count": indep_audit["summary"]["warnings"],
            "error_codes": sorted({f["code"] for f in audit_errors}),
        }
        for ae in audit_errors:
            all_errors.append(f"[{ae['code']}] {ae['message']}")
    else:
        checks["independent_audit"] = {
            "ok": False,
            "skipped": True,
            "error_count": 0,
            "warning_count": 0,
            "error_codes": ["ZIP_XML_CORRUPT"],
        }

    # 4. 核验 deviation_report 与 render_report（异常与缺失记为非阻断 WARNING，提醒人工目视复核）
    if deviation_path:
        dev_ok = deviation_path.is_file()
        checks["deviation_report_exists"] = {"ok": dev_ok}
        if not dev_ok:
            all_warnings.append(f"缺少偏差报告: {deviation_path.name}")
    if render_report_path:
        ren_ok = render_report_path.is_file()
        ren_status = None
        if ren_ok:
            rr = read_json(render_report_path)
            ren_status = rr.get("render_status")
            if ren_status in ("rendered_with_mismatch", "rendered_with_blank_pages"):
                all_warnings.append(f"PDF/PNG 渲染预警（非阻断，请目视复核预览图）: {ren_status}")
            elif rr.get("pil_qa", {}).get("blank_pages"):
                all_warnings.append(f"PIL 疑似检出空白/极简页（非阻断，请人工复核）: {rr['pil_qa']['blank_pages']}")
        else:
            all_warnings.append(f"缺少渲染报告: {render_report_path.name}")
        checks["render_report"] = {"ok": ren_ok, "render_status": ren_status}

    # 5. result.json 合同键与 case_id
    if result_json_path:
        rc = _check_result_contract(result_json_path, case_json_path)
        checks["result_contract"] = rc
        if not rc["ok"]:
            extra_codes.append("RESULT_CONTRACT_INVALID")
        all_errors.extend(rc["errors"])

    return {
        "overall_status": "pass" if len(all_errors) == 0 else "fail",
        "pptx_file": pptx_path.name,
        "error_count": len(all_errors),
        "warning_count": len(all_warnings),
        "error_codes": sorted(set(checks["independent_audit"]["error_codes"]) | set(extra_codes)),
        "errors": all_errors,
        "warnings": all_warnings,
        "checks": checks,
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="独立终检适配后 .pptx 与全部交付报告")
    parser.add_argument("--pptx", required=True, help="输出 .pptx 路径")
    parser.add_argument("--template", help="目标模板 .pptx 路径")
    parser.add_argument("--manifest", help="adaptation_manifest.json 路径")
    parser.add_argument("--deviation", help="deviation_report.json 路径")
    parser.add_argument("--render-report", help="render_report.json 路径")
    parser.add_argument("--case-json", help="case.json 路径")
    parser.add_argument("--result-json", help="result.json 路径")
    parser.add_argument("--input-manifest", help="可选：run_adapt.py 生成的 input_manifest.json 路径")
    parser.add_argument("--out", required=True, help="输出 verification_report.json 路径")
    args = parser.parse_args(argv)

    rep = verify_adaptation(
        pptx_path=Path(args.pptx),
        template_path=Path(args.template) if args.template else None,
        manifest_path=Path(args.manifest) if args.manifest else None,
        deviation_path=Path(args.deviation) if args.deviation else None,
        render_report_path=Path(args.render_report) if args.render_report else None,
        case_json_path=Path(args.case_json) if args.case_json else None,
        result_json_path=Path(args.result_json) if args.result_json else None,
        input_manifest_path=Path(args.input_manifest) if args.input_manifest else None,
    )
    write_json(args.out, rep)
    print(f"[verify_adaptation] {rep['overall_status']}: errors={rep['error_count']}, warnings={rep['warning_count']}, codes={rep['error_codes']}")
    return 0 if rep["overall_status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
