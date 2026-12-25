#!/usr/bin/env python3
"""离线全链路回归、OOXML Schema/双字体校验、run_case --auto 与负向篡改拦截测试（v2）。

全部在 tempfile 中运行，绝不污染 Skill 提交目录。
自动适应当前 Python 环境：
- 纯标准库环境下验证 stdlib OpenXML 生成/编辑/diff/回退/SVG 降级/run_case --auto/8 类负向拦截；
- 若环境安装 python-pptx / Pillow，自动加跑真 python-pptx（模板继承 + 原生工作簿图表 + 表格 +
  KPI 卡片 + cite_original_only 原图等比嵌入 + 双字体 XML 顺序）+ 局部编辑字节保护 + PIL 总览/对比图合成。
"""

from __future__ import annotations

import csv
import json
import struct
import subprocess
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from deck_diff import build_diff, render_changelog_md, render_diff_md
from deck_edit import apply_edits, rollback_version
from deck_generate import generate_deck
from deck_io import (
    NS,
    _RPR_ORDER,
    atomic_write_json,
    atomic_write_text,
    detect_cjk_and_latin_fonts,
    init_result_skeleton,
    parse_pptx,
    probe_environment,
    safe_read_json,
    scan_input_dir,
    sha256_file,
)
from deck_render import compose_before_after_diff, compose_overview_grid, inspect_rendered_png, render_deck
from run_case import run_case
from verify_edits import verify_deck


def _make_solid_png(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    def chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    raw_rows = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw_rows))
        + chunk(b"IEND", b"")
    )


def _tamper_zip_replace(src: Path, dst: Path, part_name: str, mutate_fn) -> None:
    with zipfile.ZipFile(src, "r") as zin, zipfile.ZipFile(dst, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename == part_name:
                data = mutate_fn(data)
            zout.writestr(info, data)


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def _check_ooxml_fonts_and_order(pptx_path: Path, check_cjk_runs: bool = True) -> list[str]:
    """严格检查生成/编辑出的 .pptx：
    1) a:rPr 子元素顺序必须合法（solidFill 等严格先于 latin/ea）；
    2) 含中文的 Run 必须同时声明 a:latin 和 a:ea；
    3) a:pPr 不允许存在非法 spcAft 属性；
    4) .rels 与 [Content_Types].xml 不含污染的 ns0: 前缀。
    """
    issues: list[str] = []
    a_ns = NS["a"]
    with zipfile.ZipFile(pptx_path, "r") as zf:
        for name in sorted(zf.namelist()):
            if name == "[Content_Types].xml" or name.endswith(".rels"):
                txt = zf.read(name).decode("utf-8", errors="ignore")
                if "ns0:" in txt or "xmlns:ns0=" in txt:
                    issues.append(f"{name} 存在污染的 ns0: 命名空间前缀")
            if not (name.startswith("ppt/slides/slide") or name.startswith("ppt/notesSlides/notesSlide") or name.startswith("ppt/charts/chart")):
                continue
            if not name.endswith(".xml"):
                continue
            root = ET.fromstring(zf.read(name))
            for p_pr in root.findall(f".//{{{a_ns}}}pPr"):
                if "spcAft" in p_pr.attrib:
                    issues.append(f"{name} 存在非法属性 a:pPr/@spcAft")
            for r_el in root.findall(f".//{{{a_ns}}}r"):
                t_el = r_el.find(f"{{{a_ns}}}t")
                txt = t_el.text or "" if t_el is not None else ""
                r_pr = r_el.find(f"{{{a_ns}}}rPr")
                if r_pr is None:
                    if check_cjk_runs and _has_cjk(txt):
                        issues.append(f"{name} 中文 Run 缺失 a:rPr: {txt[:20]}")
                    continue
                ranks = [_RPR_ORDER.get(c.tag.split("}")[-1], 99) for c in list(r_pr)]
                if ranks != sorted(ranks):
                    tags = [c.tag.split("}")[-1] for c in list(r_pr)]
                    issues.append(f"{name} a:rPr 子元素顺序违反 OOXML Schema: {tags}")
                if check_cjk_runs and _has_cjk(txt):
                    lat = r_pr.find(f"{{{a_ns}}}latin")
                    ea = r_pr.find(f"{{{a_ns}}}ea")
                    if lat is None or not lat.attrib.get("typeface"):
                        issues.append(f"{name} 中文 Run 缺失 a:latin: {txt[:20]}")
                    if ea is None or not ea.attrib.get("typeface"):
                        issues.append(f"{name} 中文 Run 缺失 a:ea: {txt[:20]}")
    return issues


def run_self_test() -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    env = probe_environment()
    has_pptx = bool(env["python_modules"].get("pptx"))
    has_pil = bool(env["python_modules"].get("PIL"))

    def record(name: str, ok: bool, detail: str = "") -> None:
        results.append({"test": name, "passed": bool(ok), "detail": detail})
        status = "PASS" if ok else "FAIL"
        print(f"[{status}] {name}" + (f" — {detail}" if detail else ""))

    with tempfile.TemporaryDirectory(prefix="academic_ppt_selftest_v2_") as td:
        root = Path(td)
        in_dir = root / "input"
        out_dir = root / "output"
        in_dir.mkdir()
        out_dir.mkdir()

        # 0. 双字体探测测试
        fi = detect_cjk_and_latin_fonts(force_refresh=True)
        record(
            "font_detection_cjk_latin",
            bool(fi.get("cjk_font")) and bool(fi.get("latin_font")) and "all_fonts_lower" in fi,
            f"cjk={fi['cjk_font']}(detected={fi['cjk_font_detected']}), latin={fi['latin_font']}(detected={fi['latin_font_detected']})",
        )

        # 合成输入：CSV 数据表、两种比例测试 PNG、case.json、源数值锚点、提纲
        csv_path = in_dir / "ablation.csv"
        with csv_path.open("w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["Method", "Accuracy", "LatencyMs"])
            w.writerow(["Baseline", 81.2, 19.4])
            w.writerow(["Ours", 87.3, 12.5])

        img_orig = in_dir / "orig_fig3.png"
        img_orig.write_bytes(_make_solid_png(400, 300, (30, 100, 180)))
        img_wide = in_dir / "swap_wide_fig3.png"
        img_wide.write_bytes(_make_solid_png(800, 200, (0, 150, 110)))

        case_json = in_dir / "case.json"
        atomic_write_json(case_json, {
            "case_id": "SYNTH-SELF-TEST-001",
            "title": "合成最小测试案例（非正式评测）",
            "output_contract": {
                "required_fields": [
                    "editable_deck",
                    "slide_evidence_map",
                    "render_and_version_records",
                ]
            },
        })

        scan = scan_input_dir(in_dir)
        hashes_json = root / "input_hashes.json"
        atomic_write_json(hashes_json, scan)

        outline_json = in_dir / "outline.json"
        atomic_write_json(outline_json, {
            "deck_title": "合成测试：轻量化模型汇报",
            "footer": "Synthetic Lab · Self-Test Deck",
            "theme": {"primary_color": "1B365D", "accent_color": "0072B2"},
            "slides": [
                {
                    "role": "cover",
                    "layout": "title",
                    "title": "轻量化推理框架实验汇报（合成测试）",
                    "subtitle": "保留第 1 页封面与母版绝不被后续局部编辑修改",
                    "notes": "封面页保持原始状态，用于硬校验 untouched_slides_protection。",
                },
                {
                    "role": "results",
                    "title": "核心消融结果",
                    "kpi_cards": [
                        {"label": "Ours 准确率", "value": "87.3%", "note": "vs 81.2%"},
                        {"label": "单卡延迟", "value": "12.5 ms", "note": "↓35.6%"},
                    ],
                    "bullets": [
                        "值得注意的是，在本文提出的轻量化设定下，准确率达到 87.3%，显著高于基线 81.2%（p < 0.01）。",
                        "进一步说明在单卡推理环境下延迟从 19.4 ms 下降到 12.5 ms，同时保持稳定输出。",
                        "参考 Fig. 2 对比结果与 Table 1 统计汇总，所有实验重复 5 次并报告均值。",
                        "在低资源部署场景下仍保留原有精度优势。",
                        "后续第 4 页补充原图位图证据限制说明。",
                    ],
                    "source_ref": "Section 4.1, Table 1, Fig. 2",
                    "chart": {
                        "chart_id": "fig2_ablation",
                        "chart_policy": "redraw_from_data",
                        "kind": "bar",
                        "title": "准确率对比 Accuracy (%)",
                        "source_data": "ablation.csv",
                        "category_col": "Method",
                        "value_cols": ["Accuracy"],
                        "source_ref": "Fig. 2 / ablation.csv",
                        "caption": "Fig. 2：消融实验准确率对比（87.3% vs 81.2%）。",
                    },
                    "notes": "主结果页，数据绑定真实 CSV。",
                },
                {
                    "role": "method",
                    "title": "方法框架与公平对照设计",
                    "bullets": [
                        "统一训练轮次与数据切分，消除超参偏差。",
                        "显存占用控制在 4.2 GB，满足实验室部署要求。",
                    ],
                    "table": {
                        "headers": ["配置项", "基线", "本文方法"],
                        "rows": [["训练轮次", "100", "100"], ["显存占用", "6.8 GB", "4.2 GB"]],
                    },
                    "source_ref": "Section 3.2",
                    "notes": "原始方法备注：简要解释两阶段剪枝流程。",
                },
                {
                    "role": "evidence_bitmap",
                    "title": "显微成像原图引用（仅引用不可臆造重绘）",
                    "bullets": [
                        "原图 Fig. 3 为实验位图，未附原始数值矩阵。",
                        "严格采用 cite_original_only 策略保留原始比例。",
                    ],
                    "source_ref": "Fig. 3 (bitmap only)",
                    "chart": {
                        "chart_id": "fig3_bitmap",
                        "chart_policy": "cite_original_only",
                        "image_path": "orig_fig3.png",
                        "source_ref": "Fig. 3",
                        "reason": "位图无原始数据表，严禁臆造曲线",
                        "caption": "Fig. 3：原始成像引用图（原比例 400x300）。",
                    },
                    "notes": "此页与第 5 页将在测试中重排顺序。",
                },
                {
                    "role": "limitations",
                    "title": "研究限制与后续计划",
                    "bullets": [
                        "跨数据集泛化仍待验证（当前仅覆盖 2 个基准）。",
                        "极端噪声条件下延迟波动需进一步消融。",
                    ],
                    "source_ref": "Section 5",
                    "notes": "限制页：坦诚说明尚未验证的外部域。",
                },
            ],
        })

        # 1. 生成初始基准 .pptx + OOXML Schema/双字体严格检查
        base_pptx = out_dir / "deck_base.pptx"
        gen_res = generate_deck(outline_json, base_pptx, manifest_dir=out_dir)
        parsed_v0 = parse_pptx(base_pptx)
        s1_id, s2_id, s3_id, s4_id, s5_id = [parsed_v0["slides"][i]["slide_id"] for i in range(5)]
        font_issues_v0 = _check_ooxml_fonts_and_order(base_pptx)
        cm_v0 = safe_read_json(out_dir / "chart_manifest.json")
        fig2_part = next((c.get("chart_part") for c in cm_v0["charts"] if c["chart_id"] == "fig2_ablation"), None)
        fig3_inserted = next((c.get("inserted_image") for c in cm_v0["charts"] if c["chart_id"] == "fig3_bitmap"), False)
        record(
            "generate_initial_deck",
            gen_res["slide_count"] == 5 and len(parsed_v0["protected_hashes"]) >= 3 and bool(fig2_part) and bool(fig3_inserted),
            f"backend={gen_res['backend']}, chart_part={fig2_part}, img_embedded={fig3_inserted}",
        )
        record("ooxml_dual_font_and_schema_order_v0", len(font_issues_v0) == 0, "; ".join(font_issues_v0[:3]) or "ok")

        # 源数值锚点（必须保留）
        anchors_json = root / "source_anchors.json"
        atomic_write_json(anchors_json, {
            "required_tokens": ["87.3%", "81.2%", "12.5 ms", "19.4 ms", "p < 0.01", "4.2 GB", "Fig. 2", "Fig. 3", "Table 1"],
            "forbidden_values": ["87.0%", "99.9%"],
        })

        # 2. 正向编辑轮次 1：压缩第 2 页要点（验证无重复单位回补）+ 受众备注 + 重排 4/5
        work_pptx = out_dir / "deck_edited.pptx"
        ops1_json = root / "ops_round1.json"
        atomic_write_json(ops1_json, {
            "reason": "第1轮：压缩结果页要点、调整方法页受众为评审专家、互换原图页与限制页顺序",
            "operations": [
                {"op": "compress_bullets", "slide_index": 2, "max_bullets": 4, "max_chars_per_bullet": 42},
                {"op": "retarget_audience", "slide_index": 3, "audience": "评审专家", "custom_framing": "重点回应公平基线与显存约束。"},
                {"op": "reorder_slides", "order": [1, 2, 3, 5, 4]},
            ],
        })
        v1 = apply_edits(base_pptx, ops1_json, work_pptx, versions_dir=out_dir / "versions", chart_manifest_path=out_dir / "chart_manifest.json")
        p_v1 = parse_pptx(work_pptx)
        order_ok = [s["slide_id"] for s in p_v1["slides"]] == [s1_id, s2_id, s3_id, s5_id, s4_id]
        s1_untouched = p_v1["slides"][0]["raw_sha256"] == parsed_v0["slides"][0]["raw_sha256"]
        s4_bytes_untouched = p_v1["slides"][4]["raw_sha256"] == parsed_v0["slides"][3]["raw_sha256"]
        s5_bytes_untouched = p_v1["slides"][3]["raw_sha256"] == parsed_v0["slides"][4]["raw_sha256"]
        s2_body_sh = next(sh for sh in p_v1["slides"][1]["shapes"] if sh["name"] == "Body")
        s2_body_text = s2_body_sh["text"]
        no_dup_ms = ("12.5ms" not in s2_body_text) and ("12.5 ms" in s2_body_text) and ("19.4 ms" in s2_body_text)
        s2_compressed = len([p for p in s2_body_sh["paragraphs"] if p["text"].strip()]) <= 4
        record(
            "round1_compress_retarget_reorder",
            order_ok and s1_untouched and s4_bytes_untouched and s5_bytes_untouched and s2_compressed and no_dup_ms and v1["version_id"] == "v001",
            f"order_ok={order_ok}, s1_untouched={s1_untouched}, no_dup_ms={no_dup_ms}",
        )

        # 3. 正向编辑轮次 2：更新图注 + 等比换宽图 + 新增页 + 表格内 replace_text
        ops2_json = root / "ops_round2.json"
        atomic_write_json(ops2_json, {
            "reason": "第2轮：规范化 Fig. 2 图注、等比替换 Fig. 3 位图（800x200）、更新方法页表格文本、新增附录页",
            "operations": [
                {"op": "update_chart_caption", "slide_index": 2, "chart_id": "fig2_ablation", "caption": "Fig. 2：消融实验准确率对比（87.3% vs 81.2%，p < 0.01，来源 ablation.csv）。"},
                {"op": "swap_image_keep_aspect", "slide_id": s4_id, "image_path": str(img_wide)},
                {"op": "replace_text", "slide_id": s3_id, "find": "6.8 GB", "replace": "6.8 GB (baseline)"},
                {"op": "add_slide", "insert_at": 6, "title": "附录：临时补充页", "bullets": ["用于验证 add_slide 与 delete_slide 流程。"], "notes": "临时页。"},
            ],
        })
        v2 = apply_edits(work_pptx, ops2_json, work_pptx, versions_dir=out_dir / "versions", chart_manifest_path=out_dir / "chart_manifest.json")
        p_v2 = parse_pptx(work_pptx)
        swapped_s4 = next(s for s in p_v2["slides"] if s["slide_id"] == s4_id)
        img_info = swapped_s4["images"][0]
        aspect_ok = img_info["pixel_aspect"] == 4.0 and abs(img_info["box_aspect"] - 4.0) < 0.01
        tbl_updated = "6.8 GB (baseline)" in next(s for s in p_v2["slides"] if s["slide_id"] == s3_id)["text"]
        record(
            "round2_caption_swap_aspect_table_add",
            p_v2["slide_count"] == 6 and aspect_ok and tbl_updated and v2["version_id"] == "v002",
            f"pixel_aspect={img_info['pixel_aspect']}, box_aspect={img_info['box_aspect']}, tbl_updated={tbl_updated}",
        )

        # 4. 正向编辑轮次 3：删附录页 + 扩写备注 + replace_text + update_notes + 双字体校验
        ops3_json = root / "ops_round3.json"
        atomic_write_json(ops3_json, {
            "reason": "第3轮：移除临时附录页、扩充限制页演讲备注、验证 replace_text 与 update_notes",
            "operations": [
                {"op": "delete_slide", "slide_index": 6},
                {"op": "expand_notes", "slide_id": s5_id, "points": ["回答评审潜在问题：下一步计划补充跨中心验证。"]},
                {"op": "replace_text", "slide_id": s5_id, "find": "跨数据集泛化仍待验证", "replace": "跨数据集泛化仍需补充验证"},
                {"op": "update_notes", "slide_id": s4_id, "text": "原图备注已更新：Fig. 3 为位图原图，不执行无源臆造重绘。"},
            ],
        })
        v3 = apply_edits(work_pptx, ops3_json, work_pptx, versions_dir=out_dir / "versions", chart_manifest_path=out_dir / "chart_manifest.json")
        p_v3 = parse_pptx(work_pptx)
        s5_after = next(s for s in p_v3["slides"] if s["slide_id"] == s5_id)
        s4_after = next(s for s in p_v3["slides"] if s["slide_id"] == s4_id)
        font_issues_v3 = _check_ooxml_fonts_and_order(work_pptx)
        record(
            "round3_delete_expand_replace_update_notes",
            p_v3["slide_count"] == 5
            and "跨中心验证" in s5_after["notes_text"]
            and "仍需补充验证" in s5_after["text"]
            and "原图备注已更新" in s4_after["notes_text"]
            and len(font_issues_v3) == 0,
            "; ".join(font_issues_v3[:3]) or "ok",
        )

        # 5. diff + render + result.json + verify_edits
        manifest = safe_read_json(out_dir / "versions" / "manifest.json")
        all_targets = {str(x) for v in manifest["versions"] if v.get("action") == "edit" for x in v.get("target_slide_ids", [])}
        diff_doc, clog_doc = build_diff(out_dir / "versions" / "v000" / "deck.pptx", work_pptx, target_slide_ids=all_targets, version_manifest=manifest, from_version="v000", to_version=v3["version_id"])
        atomic_write_json(out_dir / "slide_diff.json", diff_doc)
        atomic_write_text(out_dir / "slide_diff.md", render_diff_md(diff_doc))
        atomic_write_json(out_dir / "change_log.json", clog_doc)
        atomic_write_text(out_dir / "change_log.md", render_changelog_md(clog_doc))
        render_rep = render_deck(work_pptx, out_dir, before_pptx=out_dir / "versions" / "v000" / "deck.pptx")

        res_json = out_dir / "result.json"
        res_doc = init_result_skeleton(case_json, res_json, status="partial")
        res_doc.update({
            "editable_deck": "deck_edited.pptx",
            "slide_evidence_map": [{"slide_id": s["slide_id"], "citations": s["citations"]} for s in p_v3["slides"]],
            "render_and_version_records": {"render_status": render_rep["render_status"], "current_version": v3["version_id"]},
            "sources": ["ablation.csv", "orig_fig3.png", "outline.json"],
            "change_records": clog_doc["entries"],
        })
        if render_rep["render_status"] == "unavailable_fallback_svg":
            res_doc["uncertainty"].append("当前离线自测环境无 LibreOffice/pdftoppm，仅生成 SVG 线框降级预览。")
        atomic_write_json(res_json, res_doc)

        ver_pos = verify_deck(
            deck_pptx=work_pptx,
            versions_dir=out_dir / "versions",
            source_anchors_path=anchors_json,
            input_dir=in_dir,
            input_hashes_path=hashes_json,
            case_json_path=case_json,
            result_json_path=res_json,
            expected_untouched_ids=[s1_id],
        )
        atomic_write_json(out_dir / "verification_report.json", ver_pos)
        record(
            "positive_full_pipeline_verify",
            ver_pos["passed"] and diff_doc["untouched_verified"] and diff_doc["master_theme_untouched"],
            f"checks={ver_pos['checks_passed']}/{ver_pos['checks_total']}, render={render_rep['render_status']}",
        )

        # 6. 一键回退到 v000 字节级校验
        v0_sha = sha256_file(out_dir / "versions" / "v000" / "deck.pptx")
        rb_pptx = out_dir / "deck_rolled_back.pptx"
        rb_rec = rollback_version("v000", rb_pptx, versions_dir=out_dir / "versions", chart_manifest_path=out_dir / "rb_chart_manifest.json")
        rb_sha = sha256_file(rb_pptx)
        rb_manifest = safe_read_json(out_dir / "versions" / "manifest.json")
        rb_diff, rb_clog = build_diff(out_dir / "versions" / "v000" / "deck.pptx", rb_pptx, version_manifest=rb_manifest, from_version="v000", to_version=rb_rec["version_id"])
        rb_diff_p = out_dir / "rb_slide_diff.json"
        rb_clog_p = out_dir / "rb_change_log.json"
        atomic_write_json(rb_diff_p, rb_diff)
        atomic_write_json(rb_clog_p, rb_clog)
        rb_ver = verify_deck(
            deck_pptx=rb_pptx,
            versions_dir=out_dir / "versions",
            diff_json=rb_diff_p,
            changelog_json=rb_clog_p,
            chart_manifest_path=out_dir / "rb_chart_manifest.json",
        )
        record("rollback_to_v000_exact_sha256", rb_sha == v0_sha and rb_ver["passed"], f"sha_match={rb_sha == v0_sha}")

        # 7. run_case.py --auto 递归扫描乱序深层目录 + --ops 一条龙闭环测试
        messy_in = root / "messy_input"
        (messy_in / "deep" / "meta").mkdir(parents=True)
        (messy_in / "materials" / "drafts").mkdir(parents=True)
        (messy_in / "materials" / "raw").mkdir(parents=True)
        atomic_write_json(messy_in / "deep" / "meta" / "case.json", {
            "case_id": "MESSY-AUTO-002",
            "title": "乱序目录自动扫描测试",
            "output_contract": {"required_fields": ["editable_deck", "evidence_map"]},
        })
        atomic_write_text(messy_in / "materials" / "task.md", "# 任务\n将第 3 页演讲备注改为导师视角并保留第 1 页不动。\n")
        (messy_in / "materials" / "drafts" / "legacy_slides.pptx").write_bytes(base_pptx.read_bytes())
        (messy_in / "materials" / "raw" / "ablation.csv").write_bytes(csv_path.read_bytes())

        mc_work = root / "mc_work"
        mc_out = root / "mc_out"
        auto_sum, auto_rc = run_case(messy_in, mc_work, mc_out, auto=True)
        inv_exists = (mc_work / "deck_inventory.md").exists() and (mc_work / "deck_inventory.json").exists()
        v0_exists = (mc_out / "versions" / "v000" / "deck.pptx").exists()
        res_init = safe_read_json(mc_out / "result.json")
        mc_ops = mc_work / "edit_ops.json"
        atomic_write_json(mc_ops, {
            "reason": "run_case 端到端测试：切换第 3 页为导师受众",
            "operations": [{"op": "retarget_audience", "slide_index": 3, "audience": "导师"}],
        })
        ops_sum, ops_rc = run_case(messy_in, mc_work, mc_out, ops_path=mc_ops)
        mc_ver = safe_read_json(mc_out / "verification_report.json")
        record(
            "run_case_auto_recursive_and_ops",
            auto_rc == 0 and inv_exists and v0_exists
            and res_init.get("case_id") == "MESSY-AUTO-002"
            and "editable_deck" in res_init and "evidence_map" in res_init
            and ops_rc == 0 and mc_ver["passed"] and ops_sum["untouched_verified"] and ops_sum["master_theme_untouched"],
            f"auto_rc={auto_rc}, ops_rc={ops_rc}, checks={ops_sum.get('checks')}, render={ops_sum.get('render_status')}",
        )

        # 8. run_case.py --auto 无起始 .pptx，仅 CSV + MD + PNG 自动生成诚实初始稿
        gen_in = root / "gen_only_input"
        (gen_in / "docs").mkdir(parents=True)
        (gen_in / "tables").mkdir(parents=True)
        (gen_in / "figs").mkdir(parents=True)
        atomic_write_json(gen_in / "case.json", {
            "case_id": "GEN-ONLY-003",
            "title": "无起始PPT自动生成测试",
            "output_contract": {"required_fields": ["editable_deck"]},
        })
        atomic_write_text(gen_in / "docs" / "paper_excerpt.md", "# 轻量模型实验摘要\n准确率达到 87.3%，基线为 81.2%。\n参考 Fig. 2 与 Table 1。\n")
        (gen_in / "tables" / "metrics.csv").write_bytes(csv_path.read_bytes())
        (gen_in / "figs" / "raw_microscopy.png").write_bytes(img_orig.read_bytes())
        gen_work, gen_out = root / "gen_work", root / "gen_out"
        g_sum, g_rc = run_case(gen_in, gen_work, gen_out, auto=True)
        g_cm = safe_read_json(gen_out / "chart_manifest.json")
        g_policies = {c["chart_policy"] for c in g_cm["charts"]}
        record(
            "run_case_auto_generate_from_materials",
            g_rc == 0 and (gen_out / "deck.pptx").exists() and g_policies == {"redraw_from_data", "cite_original_only"} and len(_check_ooxml_fonts_and_order(gen_out / "deck.pptx")) == 0,
            f"backend={g_sum.get('generated', {}).get('backend')}, policies={sorted(g_policies)}",
        )

        # 9. PIL 视觉总览图与前后对比图合成（及空白页检测）测试
        if has_pil:
            p_dir = root / "pil_test"
            p_dir.mkdir()
            b1 = p_dir / "b1.png"
            b2 = p_dir / "b2.png"
            a1 = p_dir / "a1.png"
            a2 = p_dir / "a2.png"
            b1.write_bytes(_make_solid_png(320, 180, (255, 255, 255)))  # 纯白空白页
            b2.write_bytes(_make_solid_png(320, 180, (20, 80, 160)))
            a1.write_bytes(_make_solid_png(320, 180, (255, 255, 255)))
            a2.write_bytes(_make_solid_png(320, 180, (180, 60, 40)))
            blank_chk = inspect_rendered_png(b1)
            ov = compose_overview_grid([a1, a2], p_dir / "slides_overview.png", cols=2, blank_indices={1})
            ba = compose_before_after_diff([b1, b2], [a1, a2], p_dir / "before_after_diff.png")
            record(
                "pil_overview_and_before_after_diff",
                bool(blank_chk.get("blank_suspected"))
                and bool(ov) and (p_dir / "slides_overview.png").stat().st_size > 500
                and bool(ba) and (p_dir / "before_after_diff.png").stat().st_size > 500
                and len(ba["changed_page_pairs"]) == 1 and ba["changed_page_pairs"][0]["page_index"] == 2,
                f"blank_detected={blank_chk.get('blank_suspected')}, changed_pairs={ba['changed_page_pairs'] if ba else None}",
            )
        else:
            record("pil_overview_and_before_after_diff_skipped", True, "当前环境无 Pillow，跳过合成测试")

        # 10. 若安装 python-pptx，额外真测「模板母版继承 + 原生工作簿图表 + 局部编辑保护」
        if has_pptx:
            tpl_out = root / "tpl_generated.pptx"
            tpl_outline = root / "tpl_outline.json"
            atomic_write_json(tpl_outline, {
                "deck_title": "模板继承实测",
                "footer": "Template Inheritance Test",
                "template_pptx": str(base_pptx),
                "slides": [
                    {
                        "role": "results",
                        "title": "模板新增折线图页",
                        "bullets": ["基于模板母版追加新页，保留原有主题与母版哈希。"],
                        "chart": {
                            "chart_id": "tpl_line_1",
                            "chart_policy": "redraw_from_data",
                            "kind": "line",
                            "title": "LatencyMs 趋势",
                            "source_data": str(csv_path),
                            "category_col": "Method",
                            "value_cols": ["LatencyMs"],
                            "caption": "Fig. 4：原生折线图。",
                        },
                        "notes": "验证模板母版继承与中文双字体。",
                    }
                ],
            })
            tpl_meta = generate_deck(tpl_outline, tpl_out, manifest_dir=root / "tpl_meta")
            tpl_cm = safe_read_json(root / "tpl_meta" / "chart_manifest.json")
            tpl_parsed = parse_pptx(tpl_out)
            tpl_font_issues = _check_ooxml_fonts_and_order(tpl_out, check_cjk_runs=True)
            tpl_cpart = tpl_cm["charts"][0].get("chart_part")
            # 局部编辑模板生成稿第 6 页，断言第 1 页与母版零变更
            tpl_edit_out = root / "tpl_edited.pptx"
            tpl_ops = root / "tpl_ops.json"
            atomic_write_json(tpl_ops, {
                "reason": "仅修改新增页备注",
                "operations": [{"op": "update_notes", "slide_index": 6, "text": "模板稿备注局部更新完成。"}],
            })
            apply_edits(tpl_out, tpl_ops, tpl_edit_out, versions_dir=root / "tpl_versions", chart_manifest_path=root / "tpl_meta" / "chart_manifest.json")
            tpl_diff, _ = build_diff(tpl_out, tpl_edit_out, target_slide_ids={tpl_parsed["slides"][-1]["slide_id"]})
            record(
                "python_pptx_template_and_native_chart_e2e",
                tpl_meta["backend"] == "python-pptx+template"
                and bool(tpl_cpart)
                and tpl_parsed["slide_count"] == 6
                and tpl_diff["master_theme_untouched"] and tpl_diff["untouched_verified"]
                and len(tpl_font_issues) == 0,
                f"backend={tpl_meta['backend']}, chart_part={tpl_cpart}, font_issues={len(tpl_font_issues)}",
            )

            # 反向真打开验证：python-pptx 1.0.2 重读多轮编辑后的 work_pptx 与 stdlib-openxml 生成稿
            from pptx import Presentation as PptxPresentation

            reopened = PptxPresentation(str(work_pptx))
            reopened_charts = [shp.chart for sl in reopened.slides for shp in sl.shapes if shp.has_chart]
            vals_ok = bool(reopened_charts) and tuple(reopened_charts[0].plots[0].series[0].values) == (81.2, 87.3)
            stdlib_tmp = root / "stdlib_reopen_check.pptx"
            generate_deck(outline_json, stdlib_tmp, manifest_dir=root / "stdlib_meta", force_stdlib=True)
            reopened_std = PptxPresentation(str(stdlib_tmp))
            std_ok = len(reopened_std.slides) == 5 and len([shp for sl in reopened_std.slides for shp in sl.shapes if shp.has_chart]) == 1
            std_font_ok = len(_check_ooxml_fonts_and_order(stdlib_tmp)) == 0
            record(
                "python_pptx_reopen_edited_and_stdlib_decks",
                len(reopened.slides) == 5 and vals_ok and std_ok and std_font_ok,
                f"edited_slides={len(reopened.slides)}, chart_vals_ok={vals_ok}, stdlib_reopen_ok={std_ok}, stdlib_fonts_ok={std_font_ok}",
            )

        # 11. 负向篡改拦截测试（8 类）
        neg_s1 = root / "neg_untouched.pptx"
        _tamper_zip_replace(work_pptx, neg_s1, "ppt/slides/slide1.xml", lambda b: b.replace("合成测试".encode("utf-8"), "偷偷篡改".encode("utf-8")))
        r_s1 = verify_deck(deck_pptx=neg_s1, before_pptx=base_pptx, expected_untouched_ids=[s1_id])
        record("neg_block_untouched_slide_tamper", not r_s1["passed"] and any(not c["passed"] and c["check"] == "untouched_slides_protection" for c in r_s1["checks"]))

        neg_theme = root / "neg_theme.pptx"
        def _mutate_theme(b: bytes) -> bytes:
            import re as _re
            nb, cnt = _re.subn(rb'(<a:srgbClr val=")[0-9A-Fa-f]{6}(")', rb'\g<1>FF00FF\g<2>', b, count=1)
            assert cnt == 1 and nb != b, "测试前提失败：未成功篡改 theme1.xml"
            return nb
        _tamper_zip_replace(work_pptx, neg_theme, "ppt/theme/theme1.xml", _mutate_theme)
        r_theme = verify_deck(deck_pptx=neg_theme, before_pptx=base_pptx)
        record("neg_block_master_theme_tamper", not r_theme["passed"] and any(not c["passed"] and c["check"] == "master_theme_protection" for c in r_theme["checks"]))

        neg_round = root / "neg_rounding.pptx"
        _tamper_zip_replace(work_pptx, neg_round, "ppt/slides/slide2.xml", lambda b: b.replace(b"87.3%", b"87%"))
        r_round = verify_deck(deck_pptx=neg_round, before_pptx=base_pptx, source_anchors_path=anchors_json)
        record(
            "neg_block_numeric_rounding_87.3_to_87",
            not r_round["passed"] and any(not c["passed"] and c["check"] == "no_suspected_numeric_rounding" for c in r_round["checks"]),
        )

        neg_cit = root / "neg_citation.pptx"
        _tamper_zip_replace(work_pptx, neg_cit, "ppt/slides/slide4.xml", lambda b: b.replace(b"Fig. 3", b"some figure"))
        r_cit = verify_deck(deck_pptx=neg_cit, before_pptx=base_pptx, source_anchors_path=anchors_json)
        record(
            "neg_block_missing_citation_fig3",
            not r_cit["passed"] and any(not c["passed"] and c["check"] == "citation_integrity" for c in r_cit["checks"]),
        )

        neg_cm = root / "neg_chart_manifest.json"
        bad_cm = safe_read_json(out_dir / "chart_manifest.json")
        for ch in bad_cm["charts"]:
            if ch["chart_id"] == "fig3_bitmap":
                ch["chart_policy"] = "redraw_from_data"
                ch["source_data"] = None
                ch["upgraded_from_bitmap_without_data"] = True
        atomic_write_json(neg_cm, bad_cm)
        r_cm = verify_deck(deck_pptx=work_pptx, before_pptx=base_pptx, chart_manifest_path=neg_cm)
        record(
            "neg_block_fabricated_chart_policy",
            not r_cm["passed"] and any(not c["passed"] and c["check"] == "chart_policy_compliance" for c in r_cm["checks"]),
        )

        neg_xml = root / "neg_broken_xml.pptx"
        _tamper_zip_replace(work_pptx, neg_xml, "ppt/slides/_rels/slide2.xml.rels", lambda b: b.replace(b"../charts/chart1.xml", b"../charts/missing99.xml"))
        r_xml = verify_deck(deck_pptx=neg_xml)
        record("neg_block_broken_rels_xml", not r_xml["passed"] and any(not c["passed"] and c["check"] == "pptx_integrity" for c in r_xml["checks"]))

        bad_res = root / "neg_result.json"
        atomic_write_json(bad_res, {"case_id": "WRONG-ID", "status": "ok"})
        img_orig.write_bytes(_make_solid_png(400, 300, (255, 0, 0)))
        r_res = verify_deck(deck_pptx=work_pptx, input_dir=in_dir, input_hashes_path=hashes_json, case_json_path=case_json, result_json_path=bad_res)
        failed_names = {c["check"] for c in r_res["checks"] if not c["passed"]}
        record("neg_block_contract_and_input_tamper", ("result_json_contract" in failed_names) and ("input_immutability" in failed_names), f"failed={sorted(failed_names)}")

        bad_ops = root / "neg_redraw_ops.json"
        atomic_write_json(bad_ops, {
            "reason": "非法尝试重绘位图",
            "operations": [{"op": "redraw_chart", "slide_index": 5, "chart_id": "fig3_bitmap", "target_policy": "redraw_from_data"}],
        })
        blocked = False
        try:
            apply_edits(work_pptx, bad_ops, root / "blocked.pptx", versions_dir=root / "v_blocked", chart_manifest_path=out_dir / "chart_manifest.json")
        except ValueError as exc:
            blocked = "cite_original_only" in str(exc) or "source_data" in str(exc)
        record("neg_edit_rejects_bitmap_fabrication", blocked)

        # 12. v4 非致命告警不阻断退出码 0 + 定制 output_contract 元说明键 + Fig.3 归一化校验
        warn_dir = root / "warn_case"
        warn_dir.mkdir()
        warn_case = warn_dir / "case.json"
        atomic_write_json(warn_case, {
            "case_id": "WARN-META-004",
            "output_contract": {
                "description": "定制元说明键，不应被误判为必交字段",
                "format": "json",
                "notes": "仅说明用途",
                "editable_deck": "required",
            },
        })
        warn_res = warn_dir / "result.json"
        atomic_write_json(warn_res, {
            "case_id": "WARN-META-004",
            "status": "partial",
            "sources": ["deck.pptx"],
            "uncertainty": ["无 LibreOffice"],
            "change_records": [],
            "editable_deck": "deck.pptx",
        })
        warn_rr = warn_dir / "render_report.json"
        atomic_write_json(warn_rr, {
            "render_status": "unavailable_fallback_svg",
            "layout_warnings": [{"slide_index": 2, "shape": "Body", "type": "text_overflow_estimated"}],
            "fonts_missing_risk": [],
        })
        # Fig. 3 -> Fig.3 应视作等价引用，不触发假阳性 citation_integrity 阻断
        cit_norm_pptx = warn_dir / "cit_norm.pptx"
        _tamper_zip_replace(work_pptx, cit_norm_pptx, "ppt/slides/slide4.xml", lambda b: b.replace(b"Fig. 3", b"Fig.3"))
        r_warn = verify_deck(
            deck_pptx=cit_norm_pptx,
            before_pptx=base_pptx,
            chart_manifest_path=warn_dir / "missing_cm.json",
            source_anchors_path=None,
            case_json_path=warn_case,
            result_json_path=warn_res,
            render_report_path=warn_rr,
        )
        cli_warn = subprocess.run(
            [
                sys.executable, "-B", str(SCRIPT_DIR / "verify_edits.py"),
                "--deck", str(cit_norm_pptx),
                "--before", str(base_pptx),
                "--chart-manifest", str(warn_dir / "missing_cm.json"),
                "--case-json", str(warn_case),
                "--result-json", str(warn_res),
                "--render-report", str(warn_rr),
                "--out", str(warn_dir / "vr.json"),
            ],
            capture_output=True, text=True, timeout=30, check=False,
        )
        # 若真缺必交键 editable_deck，仍必须硬拦截返回退出码 1
        bad_meta_res = warn_dir / "bad_meta_result.json"
        atomic_write_json(bad_meta_res, {
            "case_id": "WARN-META-004",
            "status": "partial",
            "sources": [],
            "uncertainty": [],
            "change_records": [],
        })
        r_miss_req = verify_deck(deck_pptx=work_pptx, case_json_path=warn_case, result_json_path=bad_meta_res)
        w_set = set(r_warn.get("warnings", []))
        expected_w = {"render_report_status", "source_anchors_provided", "chart_manifest_optional_fields", "output_contract_meta_keys"}
        record(
            "verifier_warnings_do_not_block_exit_zero",
            r_warn["passed"] and cli_warn.returncode == 0
            and expected_w.issubset(w_set)
            and (not r_miss_req["passed"]) and any(not c["passed"] and c["check"] == "result_json_contract" for c in r_miss_req["checks"]),
            f"cli_rc={cli_warn.returncode}, warnings={sorted(w_set)}, miss_req_blocked={not r_miss_req['passed']}",
        )

        # 13. CLI 子进程端到端 smoke 检查（run_case.py 与 verify_edits.py）
        cli_ver = subprocess.run(
            [sys.executable, "-B", str(SCRIPT_DIR / "verify_edits.py"), "--deck", str(rb_pptx), "--versions-dir", str(out_dir / "versions"), "--diff-json", str(rb_diff_p), "--changelog-json", str(rb_clog_p), "--chart-manifest", str(out_dir / "rb_chart_manifest.json"), "--out", str(root / "cli_ver.json")],
            capture_output=True, text=True, timeout=30, check=False,
        )
        cli_run = subprocess.run(
            [sys.executable, "-B", str(SCRIPT_DIR / "run_case.py"), "--auto", "--input-dir", str(messy_in), "--work-dir", str(root / "cli_w"), "--out-dir", str(root / "cli_o")],
            capture_output=True, text=True, timeout=30, check=False,
        )
        record("cli_verify_and_run_case_exit_zero", cli_ver.returncode == 0 and cli_run.returncode == 0, f"ver_rc={cli_ver.returncode}, run_rc={cli_run.returncode}")

    passed = sum(1 for r in results if r["passed"])
    total = len(results)
    summary = {"passed_all": passed == total, "passed": passed, "total": total, "has_pptx": has_pptx, "has_pil": has_pil, "results": results}
    print(json.dumps({"passed_all": summary["passed_all"], "passed": passed, "total": total, "has_pptx": has_pptx, "has_pil": has_pil}, ensure_ascii=False))
    return summary


if __name__ == "__main__":
    res = run_self_test()
    raise SystemExit(0 if res["passed_all"] else 1)
