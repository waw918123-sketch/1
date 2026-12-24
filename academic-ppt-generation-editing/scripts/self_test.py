#!/usr/bin/env python3
"""离线全链路回归与负向篡改拦截测试（全量在 tempfile 中运行，绝不污染 Skill 目录）。

覆盖测试：
1. 生成 5 页合成学术初始稿（含母版/主题/页脚、redraw_from_data 真实 CSV 绑定图、cite_original_only 位图）；
2. 正向编辑链路：压缩第 2 页要点保留精确数字、第 3 页面向“评审专家”受众备注、重排第 4/5 页、保留第 1 页和母版不动；
3. 附加操作：update_chart_caption、swap_image_keep_aspect（等比不拉伸）、add_slide、delete_slide；
4. deck_diff 逐页差异报告 + deck_render（真实渲染或诚实 SVG 线框降级）+ verify_edits 全量 PASS；
5. --rollback v000 一键回退字节级 SHA-256 还原验证；
6. 8 类负向篡改拦截测试：越权改非目标页、破坏母版主题、悄悄取整科学数字(87.3%→87%)、丢失图表引用(Fig. 3)、
   将 cite_original_only 标成无源臆造重绘、破坏 .pptx 内部 XML/.rels 断链、result.json 缺契约键与输入篡改、
   deck_edit 直接拒绝对 cite_original_only 图表执行臆造重绘。
"""

from __future__ import annotations

import csv
import json
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from deck_diff import build_diff, render_changelog_md, render_diff_md
from deck_edit import apply_edits, rollback_version
from deck_generate import generate_deck
from deck_io import (
    atomic_write_json,
    atomic_write_text,
    init_result_skeleton,
    parse_pptx,
    safe_read_json,
    scan_input_dir,
    sha256_file,
)
from deck_render import render_deck
from verify_edits import verify_deck


def _make_solid_png(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    """纯标准库生成合法 PNG 图片，用于零依赖测试图片纵横比缩放。"""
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


def run_self_test() -> dict[str, Any]:
    results: list[dict[str, Any]] = []

    def record(name: str, ok: bool, detail: str = "") -> None:
        results.append({"test": name, "passed": bool(ok), "detail": detail})
        status = "PASS" if ok else "FAIL"
        print(f"[{status}] {name}" + (f" — {detail}" if detail else ""))

    with tempfile.TemporaryDirectory(prefix="academic_ppt_selftest_") as td:
        root = Path(td)
        in_dir = root / "input"
        out_dir = root / "output"
        in_dir.mkdir()
        out_dir.mkdir()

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
            "theme": {"primary_color": "1B365D", "accent_color": "0072B2", "title_font": "Calibri", "body_font": "Calibri"},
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
                        "title": "Accuracy (%) Comparison",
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

        # 1. 生成初始基准 .pptx
        base_pptx = out_dir / "deck_base.pptx"
        gen_res = generate_deck(outline_json, base_pptx, manifest_dir=out_dir)
        parsed_v0 = parse_pptx(base_pptx)
        s1_id = parsed_v0["slides"][0]["slide_id"]
        s2_id = parsed_v0["slides"][1]["slide_id"]
        s3_id = parsed_v0["slides"][2]["slide_id"]
        s4_id = parsed_v0["slides"][3]["slide_id"]
        s5_id = parsed_v0["slides"][4]["slide_id"]
        record(
            "generate_initial_deck",
            gen_res["slide_count"] == 5 and len(parsed_v0["protected_hashes"]) >= 3,
            f"backend={gen_res['backend']}, charts={gen_res['chart_count']}",
        )

        # 源数值锚点（必须保留）
        anchors_json = root / "source_anchors.json"
        atomic_write_json(anchors_json, {
            "required_tokens": ["87.3%", "81.2%", "12.5 ms", "19.4 ms", "p < 0.01", "4.2 GB", "Fig. 2", "Fig. 3", "Table 1"],
            "forbidden_values": ["87.0%", "99.9%"],
        })

        # 2. 正向编辑轮次 1：压缩第 2 页要点 + 第 3 页受众改为评审专家 + 重排 4/5 页 + 保留第 1 页和母版不动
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
        s2_compressed = len([p for p in s2_body_sh["paragraphs"] if p["text"].strip()]) <= 4
        record(
            "round1_compress_retarget_reorder",
            order_ok and s1_untouched and s4_bytes_untouched and s5_bytes_untouched and s2_compressed and v1["version_id"] == "v001",
            f"order_ok={order_ok}, s1_untouched={s1_untouched}, s2_bullets_after={len([p for p in s2_body_sh['paragraphs'] if p['text'].strip()])}, reordered_raw_bytes_same={s4_bytes_untouched and s5_bytes_untouched}",
        )

        # 3. 正向编辑轮次 2：更新图注 + 等比替换宽图（此时原图页已排到第 5 页！）+ 新增补充页 + 再删除新增页
        ops2_json = root / "ops_round2.json"
        atomic_write_json(ops2_json, {
            "reason": "第2轮：规范化 Fig. 2 图注并等比替换 Fig. 3 位图（800x200）",
            "operations": [
                {"op": "update_chart_caption", "slide_index": 2, "chart_id": "fig2_ablation", "caption": "Fig. 2：消融实验准确率对比（87.3% vs 81.2%，p < 0.01，来源 ablation.csv）。"},
                {"op": "swap_image_keep_aspect", "slide_id": s4_id, "image_path": str(img_wide)},
                {"op": "add_slide", "insert_at": 6, "title": "附录：临时补充页", "bullets": ["用于验证 add_slide 与 delete_slide 流程。"], "notes": "临时页。"},
            ],
        })
        v2 = apply_edits(work_pptx, ops2_json, work_pptx, versions_dir=out_dir / "versions", chart_manifest_path=out_dir / "chart_manifest.json")
        p_v2 = parse_pptx(work_pptx)
        swapped_s4 = next(s for s in p_v2["slides"] if s["slide_id"] == s4_id)
        img_info = swapped_s4["images"][0]
        aspect_ok = img_info["pixel_aspect"] == 4.0 and abs(img_info["box_aspect"] - 4.0) < 0.01
        record(
            "round2_caption_swap_aspect_add",
            p_v2["slide_count"] == 6 and aspect_ok and v2["version_id"] == "v002",
            f"pixel_aspect={img_info['pixel_aspect']}, box_aspect={img_info['box_aspect']}",
        )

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
        record(
            "round3_delete_expand_replace_update_notes",
            p_v3["slide_count"] == 5
            and "跨中心验证" in s5_after["notes_text"]
            and "仍需补充验证" in s5_after["text"]
            and "原图备注已更新" in s4_after["notes_text"],
        )

        # 4. 生成逐页 diff + 渲染降级/真实渲染 + result.json 契约 + verify_edits PASS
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

        # 5. 一键回退到 v000 并校验 SHA-256 完全一致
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

        # 6. 负向篡改拦截测试（8 类）
        # 6a. 越权改动非目标页（第 1 页正文）
        neg_s1 = root / "neg_untouched.pptx"
        _tamper_zip_replace(work_pptx, neg_s1, "ppt/slides/slide1.xml", lambda b: b.replace("合成测试".encode("utf-8"), "偷偷篡改".encode("utf-8")))
        r_s1 = verify_deck(deck_pptx=neg_s1, before_pptx=base_pptx, expected_untouched_ids=[s1_id])
        record("neg_block_untouched_slide_tamper", not r_s1["passed"] and any(not c["passed"] and c["check"] == "untouched_slides_protection" for c in r_s1["checks"]))

        # 6b. 破坏母版/主题 XML
        neg_theme = root / "neg_theme.pptx"
        _tamper_zip_replace(work_pptx, neg_theme, "ppt/theme/theme1.xml", lambda b: b.replace(b"1B365D", b"FF0000"))
        r_theme = verify_deck(deck_pptx=neg_theme, before_pptx=base_pptx)
        record("neg_block_master_theme_tamper", not r_theme["passed"] and any(not c["passed"] and c["check"] == "master_theme_protection" for c in r_theme["checks"]))

        # 6c. 悄悄改写科学数字 87.3% -> 87%
        neg_round = root / "neg_rounding.pptx"
        _tamper_zip_replace(work_pptx, neg_round, "ppt/slides/slide2.xml", lambda b: b.replace(b"87.3%", b"87%"))
        r_round = verify_deck(deck_pptx=neg_round, before_pptx=base_pptx, source_anchors_path=anchors_json)
        record(
            "neg_block_numeric_rounding_87.3_to_87",
            not r_round["passed"] and any(not c["passed"] and c["check"] == "no_suspected_numeric_rounding" for c in r_round["checks"]),
        )

        # 6d. 丢失图表引用 Fig. 3
        neg_cit = root / "neg_citation.pptx"
        _tamper_zip_replace(work_pptx, neg_cit, "ppt/slides/slide4.xml", lambda b: b.replace(b"Fig. 3", b"some figure"))
        r_cit = verify_deck(deck_pptx=neg_cit, before_pptx=base_pptx, source_anchors_path=anchors_json)
        record(
            "neg_block_missing_citation_fig3",
            not r_cit["passed"] and any(not c["passed"] and c["check"] == "citation_integrity" for c in r_cit["checks"]),
        )

        # 6e. 把 cite_original_only 标成臆造重绘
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

        # 6f. 破坏 .pptx 内部 XML / .rels 断链
        neg_xml = root / "neg_broken_xml.pptx"
        _tamper_zip_replace(work_pptx, neg_xml, "ppt/slides/_rels/slide2.xml.rels", lambda b: b.replace(b"../charts/chart1.xml", b"../charts/missing99.xml"))
        r_xml = verify_deck(deck_pptx=neg_xml)
        record("neg_block_broken_rels_xml", not r_xml["passed"] and any(not c["passed"] and c["check"] == "pptx_integrity" for c in r_xml["checks"]))

        # 6g. result.json 缺 output_contract 键 + 输入文件被篡改
        bad_res = root / "neg_result.json"
        atomic_write_json(bad_res, {"case_id": "WRONG-ID", "status": "ok"})
        img_orig.write_bytes(_make_solid_png(400, 300, (255, 0, 0)))  # 篡改输入文件副本
        r_res = verify_deck(deck_pptx=work_pptx, input_dir=in_dir, input_hashes_path=hashes_json, case_json_path=case_json, result_json_path=bad_res)
        failed_names = {c["check"] for c in r_res["checks"] if not c["passed"]}
        record("neg_block_contract_and_input_tamper", ("result_json_contract" in failed_names) and ("input_immutability" in failed_names), f"failed={sorted(failed_names)}")

        # 6h. deck_edit 直接拒绝将 cite_original_only 图表无源重绘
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

        # 7. CLI 子进程端到端 smoke 检查（python -B）
        cli_proc = subprocess.run(
            [sys.executable, "-B", str(SCRIPT_DIR / "verify_edits.py"), "--deck", str(rb_pptx), "--versions-dir", str(out_dir / "versions"), "--diff-json", str(rb_diff_p), "--changelog-json", str(rb_clog_p), "--chart-manifest", str(out_dir / "rb_chart_manifest.json"), "--out", str(root / "cli_ver.json")],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        record("cli_verify_edits_exit_zero", cli_proc.returncode == 0, f"rc={cli_proc.returncode}")

    passed = sum(1 for r in results if r["passed"])
    total = len(results)
    summary = {"passed_all": passed == total, "passed": passed, "total": total, "results": results}
    print(json.dumps({"passed_all": summary["passed_all"], "passed": passed, "total": total}, ensure_ascii=False))
    return summary


if __name__ == "__main__":
    res = run_self_test()
    raise SystemExit(0 if res["passed_all"] else 1)
