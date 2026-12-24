#!/usr/bin/env python3
"""阶段 4：科研可视化产物独立核验与源数据统计量复算对账器。"""

from __future__ import annotations

import argparse
import math
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
import render_viz as rv
import viz_common as vc


def _close(a: Any, b: Any, tol: float = 1e-4) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    try:
        return abs(float(a) - float(b)) <= tol * max(1.0, abs(float(b)))
    except (TypeError, ValueError):
        return False


def verify_outputs(
    out_dir: Path,
    case_json: Optional[Path] = None,
    result_json: Optional[Path] = None,
) -> Dict[str, Any]:
    checks: List[Dict[str, Any]] = []

    def add_check(name: str, passed: bool, detail: str) -> None:
        checks.append({"name": name, "passed": bool(passed), "detail": detail})

    required_files = [
        "run_manifest.json",
        "plot_data_trace.json",
        "viz_spec_applied.json",
        "viz_report.json",
        "viz_report.md",
        "captions.json",
        "captions.md",
        "reproduce_plot.py",
    ]
    missing = [f for f in required_files if not (out_dir / f).exists()]
    add_check("required_artifacts_present", len(missing) == 0, f"缺失: {missing}" if missing else "所有必需产物齐全")
    if missing:
        return {"overall_passed": False, "checks": checks}

    manifest = vc.load_json(out_dir / "run_manifest.json")
    trace = vc.load_json(out_dir / "plot_data_trace.json")
    spec = vc.load_json(out_dir / "viz_spec_applied.json")
    report = vc.load_json(out_dir / "viz_report.json")
    report_md = (out_dir / "viz_report.md").read_text(encoding="utf-8")
    captions = vc.load_json(out_dir / "captions.json")
    captions_md = (out_dir / "captions.md").read_text(encoding="utf-8")

    # 1. 输入不可变性 SHA256
    src_path = Path(manifest["input_path"])
    if src_path.exists():
        cur_sha = vc.sha256_file(src_path)
        ok_sha = cur_sha == manifest["input_sha256"] == trace["source"]["sha256"]
        add_check("input_immutability_sha256", ok_sha, f"当前={cur_sha[:12]}，清单={manifest['input_sha256'][:12]}")
    else:
        add_check("input_immutability_sha256", False, f"源文件不存在: {src_path}")
        return {"overall_passed": False, "checks": checks}

    # 2. 输出文件哈希校验
    bad_hashes = []
    for rel, exp_hash in manifest.get("output_hashes", {}).items():
        fp = out_dir / rel
        if not fp.exists() or vc.sha256_file(fp) != exp_hash:
            bad_hashes.append(rel)
    add_check("output_hashes_match", len(bad_hashes) == 0, f"哈希不匹配: {bad_hashes}" if bad_hashes else f"已校验 {len(manifest.get('output_hashes', {}))} 个输出文件")

    # 3. 图件文件合法性（SVG XML + 物理最小字号 / PNG DPI / PDF 字体）
    _, journals_ref = vc.load_references()
    jspec_ref = journals_ref.get("journals", {}).get(spec.get("journal", "nature"), {})
    min_pt_floor = float(jspec_ref.get("min_font_pt", 5.0))
    width_mm_ref = float(jspec_ref.get("widths_mm", {}).get(spec.get("column_layout", "double"), 183))
    fig_files = list(report.get("exported_files", {}).values())
    add_check("figure_exported", len(fig_files) > 0, f"导出图件数={len(fig_files)}")
    svg_ok = False
    for fstr in fig_files:
        fp = Path(fstr)
        if not fp.exists():
            add_check(f"file_exists_{fp.name}", False, f"图文件不存在: {fp}")
            continue
        if fp.suffix.lower() == ".svg":
            try:
                raw_svg = fp.read_text(encoding="utf-8")
                root = ET.fromstring(raw_svg)
                has_bad_nan = ">NaN<" in raw_svg or ">nan<" in raw_svg
                has_size = bool(root.attrib.get("width")) and bool(root.attrib.get("height"))
                panel_ids_ok = all(p["panel_id"] in raw_svg for p in spec.get("panels", []))
                svg_ok = has_size and (not has_bad_nan) and panel_ids_ok and len(raw_svg) > 300
                add_check(
                    f"svg_integrity_{fp.name}",
                    svg_ok,
                    f"width={root.attrib.get('width')}, height={root.attrib.get('height')}, has_nan={has_bad_nan}, panels_ok={panel_ids_ok}",
                )
                font_audit = vc.audit_svg_font_sizes(raw_svg, width_mm_ref, min_pt_floor)
                add_check(
                    f"svg_font_floor_{fp.name}",
                    font_audit.get("status") == "pass",
                    str(font_audit),
                )
            except Exception as exc:
                add_check(f"svg_integrity_{fp.name}", False, f"SVG XML 解析失败: {exc}")
        elif fp.suffix.lower() == ".png":
            pinfo = vc.parse_png_info(fp)
            dpi_ok = pinfo.get("valid") and (pinfo.get("dpi_x") is None or pinfo["dpi_x"] >= 299.0)
            add_check(f"png_spec_{fp.name}", dpi_ok, str(pinfo))
        elif fp.suffix.lower() == ".pdf":
            pdf_info = vc.parse_pdf_info(fp)
            add_check(f"pdf_spec_{fp.name}", pdf_info["valid"] and pdf_info["has_font_dict"], str(pdf_info))

    # 4. 独立重读源数据并逐面板复算核心统计量对账
    src_cfg = spec["source"]
    _, rows, _ = vc.load_table(
        Path(src_cfg["path"]),
        fmt=src_cfg.get("format", "auto"),
        table=src_cfg.get("table"),
        sql=src_cfg.get("sql"),
    )
    missing_tokens = src_cfg.get("missing_tokens", list(vc.DEFAULT_MISSING_TOKENS))
    global_eb = str(spec.get("statistical_notes", {}).get("error_bar", "ci95")).lower()
    alpha_level = float(spec.get("statistical_notes", {}).get("alpha_level", 0.05))
    stat_mismatches: List[str] = []

    trace_by_id = {p["panel_id"]: p for p in trace.get("panels", [])}
    for p in spec.get("panels", []):
        pid = p["panel_id"]
        tp = trace_by_id.get(pid)
        if not tp:
            stat_mismatches.append(f"面板 {pid} 在 plot_data_trace.json 中缺失")
            continue
        recomp = rv._compute_panel_data(p, rows, missing_tokens, global_eb, alpha_level)
        if tp.get("n_valid") != recomp.get("n_valid"):
            stat_mismatches.append(f"{pid}.n_valid: trace={tp.get('n_valid')} vs recomputed={recomp.get('n_valid')}")
        if tp.get("true_zero_count") != recomp.get("true_zero_count"):
            stat_mismatches.append(f"{pid}.true_zero_count: trace={tp.get('true_zero_count')} vs recomputed={recomp.get('true_zero_count')}")
        ct = p["chart_type"]
        if ct in ("scatter", "scatter_regression"):
            if not _close(tp.get("pearson", {}).get("r"), recomp.get("pearson", {}).get("r")):
                stat_mismatches.append(f"{pid}.pearson.r 不一致")
            if recomp.get("regression", {}).get("valid"):
                if not _close(tp.get("regression", {}).get("slope"), recomp.get("regression", {}).get("slope")):
                    stat_mismatches.append(f"{pid}.regression.slope 不一致")
                if not _close(tp.get("regression", {}).get("r2"), recomp.get("regression", {}).get("r2")):
                    stat_mismatches.append(f"{pid}.regression.r2 不一致")
            for gname, gr_exp in recomp.get("regression_by_group", {}).items():
                gr_got = tp.get("regression_by_group", {}).get(gname, {})
                for k in ("n", "r", "slope", "intercept", "r2"):
                    if not _close(gr_got.get(k), gr_exp.get(k)):
                        stat_mismatches.append(f"{pid}.regression_by_group.{gname}.{k} 不一致")
        elif ct in ("box_jitter", "summary_bar"):
            for g, gst in recomp.get("group_stats", {}).items():
                tg = tp.get("group_stats", {}).get(g, {})
                for k in ("n", "mean", "median", "sd", "ci95_low", "ci95_high", "true_zero_count"):
                    if not _close(tg.get(k), gst.get(k)):
                        stat_mismatches.append(f"{pid}.group_stats.{g}.{k} 不一致")
            if tp.get("empty_groups_with_only_missing") != recomp.get("empty_groups_with_only_missing"):
                stat_mismatches.append(f"{pid}.empty_groups_with_only_missing 不一致")
            tr_exp = recomp.get("test_result", {})
            tr_got = tp.get("test_result", {})
            if tr_exp.get("valid") and not _close(tr_got.get("p"), tr_exp.get("p")):
                stat_mismatches.append(f"{pid}.test_result.p 不一致")
            kw_exp = recomp.get("kruskal_wallis", {})
            kw_got = tp.get("kruskal_wallis", {})
            if kw_exp.get("valid") and not _close(kw_got.get("p"), kw_exp.get("p")):
                stat_mismatches.append(f"{pid}.kruskal_wallis.p 不一致")
            pw_exp = recomp.get("pairwise_tests", [])
            pw_got = tp.get("pairwise_tests", [])
            if len(pw_exp) != len(pw_got):
                stat_mismatches.append(f"{pid}.pairwise_tests 数量不一致")
            else:
                for pa, pb in zip(pw_got, pw_exp):
                    if not _close(pa.get("q_fdr"), pb.get("q_fdr")) or not _close(pa.get("p_holm"), pb.get("p_holm")):
                        stat_mismatches.append(f"{pid}.pairwise_tests.{pb['group_a']}_vs_{pb['group_b']}.q_fdr/p_holm 不一致")
        elif ct == "histogram":
            for k in ("n", "mean", "median", "outlier_count_iqr"):
                if not _close(tp.get("stats", {}).get(k), recomp.get("stats", {}).get(k)):
                    stat_mismatches.append(f"{pid}.stats.{k} 不一致")
        elif ct == "corr_heatmap":
            tm = tp.get("matrix_r", [])
            rm = recomp.get("matrix_r", [])
            for i in range(len(rm)):
                for j in range(len(rm[i])):
                    if not _close(tm[i][j], rm[i][j]):
                        stat_mismatches.append(f"{pid}.matrix_r[{i}][{j}] 不一致")
        elif ct == "line_trend":
            for g, items in recomp.get("series", {}).items():
                t_items = tp.get("series", {}).get(g, [])
                if len(items) != len(t_items):
                    stat_mismatches.append(f"{pid}.series.{g} 长度不一致")
                    continue
                for a, b in zip(t_items, items):
                    if not _close(a.get("mean"), b.get("mean")):
                        stat_mismatches.append(f"{pid}.series.{g}.{b['x_label']}.mean 不一致")
    add_check(
        "source_to_figure_stat_recompute",
        len(stat_mismatches) == 0,
        f"统计不一致: {stat_mismatches}" if stat_mismatches else f"全部 {len(spec.get('panels', []))} 个面板统计量独立复算 100% 一致",
    )

    # 5. 反模式与禁用色标复核
    palettes, _ = vc.load_references()
    banned = {b.lower() for b in palettes.get("banned", [])}
    pal_name = str(spec.get("palette", "")).lower()
    bar_bad = [p["panel_id"] for p in spec.get("panels", []) if p.get("chart_type") == "summary_bar" and p.get("y_baseline", 0) != 0]
    anti_ok = (pal_name not in banned) and (len(bar_bad) == 0)
    add_check("anti_pattern_guard", anti_ok, f"palette={pal_name}, truncated_bars={bar_bad}")

    # 6. 色盲与灰度审计复核
    colors = palettes.get("categorical", {}).get(pal_name, {}).get("colors", [])
    cvd_audit = vc.audit_categorical_palette(colors, n_used=min(len(colors), 6))
    add_check("palette_cvd_grayscale_audit", cvd_audit["status"] in ("pass", "warn"), str(cvd_audit))

    # 7. 图注完整度核验
    sha_prefix = manifest["input_sha256"][:12]
    cap_checks = [
        sha_prefix in captions_md,
        ("n =" in captions_md or "N =" in captions_md),
        ("误差棒" in captions_md and "Error bars" in captions_md),
        all(f"({p['panel_id']})" in captions_md for p in spec.get("panels", [])),
        bool(captions.get("caption_zh")) and bool(captions.get("caption_en")),
    ]
    add_check("caption_completeness", all(cap_checks), f"checks={cap_checks}, sha_prefix={sha_prefix}")

    # 8. viz_report.md 与 viz_report.json 数字一致性核验
    md_checks = [
        report["figure_id"] in report_md,
        report["source"]["sha256"] in report_md,
        f"`{report['source']['row_count']}`" in report_md,
        all(f"| {p['panel_id']} | `{p['chart_type']}` | {p['n_valid']} | {p.get('true_zero_count', 0)} |" in report_md for p in report["panels"]),
    ]
    add_check("report_md_json_consistency", all(md_checks), f"md_checks={md_checks}")

    # 9. 编码告警披露检查
    src_enc_warns = trace.get("source", {}).get("encoding_warnings", [])
    rep_limits = " ".join(report.get("limitations", []))
    enc_disc_ok = all((w in rep_limits) for w in src_enc_warns) if src_enc_warns else True
    add_check("encoding_warnings_disclosed", enc_disc_ok, f"warnings={len(src_enc_warns)}, disclosed={enc_disc_ok}")

    # 10. result.json 与 case.json output_contract 核验
    if case_json and case_json.exists() and result_json and result_json.exists():
        cdata = vc.load_json(case_json)
        rdata = vc.load_json(result_json)
        exp_id = cdata.get("case_id", cdata.get("id"))
        id_ok = rdata.get("case_id") == exp_id
        contract = cdata.get("output_contract")
        if isinstance(contract, dict):
            req_keys = list(contract.keys())
        elif isinstance(contract, list):
            req_keys = [k for k in contract if isinstance(k, str)]
        else:
            req_keys = []
        missing_keys = [k for k in req_keys if k not in rdata]
        meta_ok = all(k in rdata for k in ("status", "sources", "uncertainty"))
        add_check(
            "output_contract_compliance",
            id_ok and len(missing_keys) == 0 and meta_ok,
            f"case_id_match={id_ok}, missing_keys={missing_keys}, has_status_sources_uncertainty={meta_ok}",
        )

    overall = all(c["passed"] for c in checks)
    return {"overall_passed": overall, "checks": checks}


def main() -> int:
    ap = argparse.ArgumentParser(description="独立核验科研数据可视化产物与源数据一致性")
    ap.add_argument("--out-dir", required=True, help="渲染输出目录（如 /app/output）")
    ap.add_argument("--case-json", default=None, help="可选：/input/case.json")
    ap.add_argument("--result-json", default=None, help="可选：/app/output/result.json")
    ap.add_argument("--out", default=None, help="可选：保存 verification_report.json 路径")
    args = ap.parse_args()

    res = verify_outputs(
        Path(args.out_dir),
        Path(args.case_json) if args.case_json else None,
        Path(args.result_json) if args.result_json else None,
    )
    if args.out:
        vc.save_json(Path(args.out), res)
    status = "PASS" if res["overall_passed"] else "FAIL"
    print(f"[{status}] overall_passed={res['overall_passed']} ({sum(c['passed'] for c in res['checks'])}/{len(res['checks'])} checks passed)")
    for c in res["checks"]:
        mark = "OK" if c["passed"] else "FAIL"
        print(f"  [{mark}] {c['name']}: {c['detail']}")
    return 0 if res["overall_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
