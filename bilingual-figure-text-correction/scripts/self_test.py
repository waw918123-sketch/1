#!/usr/bin/env python3
"""离线全链路回归与负向篡改拦截测试（仅使用系统临时目录，绝不污染提交包）。"""

from __future__ import annotations

import html
import json
import struct
import sys
import tempfile
import zlib
from pathlib import Path
from typing import Any, Dict, List

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from apply_text_edits import apply_raster_overlay, apply_svg_edits, generate_prompt_pack
from audit_labels import build_audit, render_audit_csv, render_audit_md
from inspect_labels import inspect_case
from layout_engine import build_layout_report, wrap_line_smart
from text_common import (
    atomic_write_json,
    atomic_write_text,
    read_image_info,
    read_json_auto,
    read_text_auto,
)
from verify_labels import run_verification


def _make_tiny_png(path: Path, width: int = 320, height: int = 180) -> None:
    """纯标准库生成合法 RGB PNG 测试图（无二进制夹带进提交包）。"""
    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw_rows = bytearray()
    for y in range(height):
        raw_rows.append(0)  # filter type 0
        for x in range(width):
            # 在右下角画一个彩色测试区块作为非目标图形
            if 220 <= x <= 290 and 100 <= y <= 155:
                raw_rows.extend((31, 119, 180))
            else:
                raw_rows.extend((255, 255, 255))
    idat = zlib.compress(bytes(raw_rows))
    png = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")
    path.write_bytes(png)


def _make_sample_svg(path: Path, labels: List[Dict[str, Any]], width: int = 640, height: int = 360) -> None:
    text_elems = []
    for lbl in labels:
        x = lbl.get("anchor", [120, 60])[0]
        y = lbl.get("anchor", [120, 60])[1]
        text_elems.append(
            f'  <text id="{html.escape(str(lbl["svg_id"]), quote=True)}" x="{x}" y="{y}" font-size="14" font-family="Arial" '
            f'text-anchor="middle" fill="#222222">{html.escape(str(lbl["source_text"]))}</text>'
        )
    svg = (
        f'<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}">\n'
        f'  <rect x="0" y="0" width="{width}" height="{height}" fill="#ffffff"/>\n'
        f'  <rect id="bar1" x="80" y="210" width="90" height="100" fill="#1f77b4" stroke="#0d3b66" stroke-width="1.5"/>\n'
        f'  <path id="curve1" d="M 80 200 C 180 180, 260 140, 420 120" fill="none" stroke="#d95f02" stroke-width="2"/>\n'
        f'  <line id="axis_x" x1="50" y1="310" x2="590" y2="310" stroke="#333333" stroke-width="1.5"/>\n'
        + "\n".join(text_elems)
        + "\n</svg>\n"
    )
    atomic_write_text(path, svg)


def _run_svg_pipeline(
    tmp: Path,
    name: str,
    case_data: Dict[str, Any],
    task_md_text: str,
    svg_labels: List[Dict[str, Any]],
    apply_avoidance: bool = True,
) -> Dict[str, Path]:
    sub = tmp / name
    inp = sub / "input"
    work = sub / "work"
    out = sub / "output"
    inp.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)

    src_svg = inp / "figure.svg"
    _make_sample_svg(src_svg, svg_labels)
    case_path = inp / "case.json"
    atomic_write_json(case_path, case_data)
    task_path = inp / "task.md"
    atomic_write_text(task_path, task_md_text)

    plan_path = work / "label_plan.json"
    manifest_path = work / "input_manifest.json"
    result_path = out / "result.json"
    plan = inspect_case(inp, case_path, task_path, work, plan_path, manifest_path, result_path)

    layout = build_layout_report(plan=plan, apply_avoidance=apply_avoidance)
    layout_path = work / "layout_report.json"
    atomic_write_json(layout_path, layout)

    edited_svg = out / "edited_figure.svg"
    svg_edit_res = apply_svg_edits(src_svg, edited_svg, plan, layout)
    edit_report_path = out / "edit_report.json"
    atomic_write_json(edit_report_path, {"executed_mode": "svg", "svg_edit": svg_edit_res})

    audit = build_audit(plan, layout, {"svg_edit": svg_edit_res}, edited_svg, None)
    audit_path = out / "label_audit.json"
    atomic_write_json(audit_path, audit)
    atomic_write_text(out / "label_audit.md", render_audit_md(audit))
    atomic_write_text(out / "label_audit.csv", render_audit_csv(audit))

    # 更新为最终诚实 result.json
    res_obj, _, _ = read_json_auto(result_path)
    res_obj["status"] = "completed"
    res_obj["generated_languages"] = [plan["target_language"]]
    res_obj["verification_status"] = "pending_independent_verify"
    res_obj["edited_figure"] = edited_svg.name
    res_obj["label_audit"] = audit_path.name
    res_obj["artifacts"] = {"edited_figure": edited_svg.name, "label_audit_json": audit_path.name}
    atomic_write_json(result_path, res_obj)

    return {
        "inp": inp,
        "case": case_path,
        "manifest": manifest_path,
        "plan": plan_path,
        "layout": layout_path,
        "audit": audit_path,
        "result": result_path,
        "src_svg": src_svg,
        "edited_svg": edited_svg,
        "out": out,
        "work": work,
    }


def _assert(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def run_all_tests() -> Dict[str, Any]:
    results: List[Dict[str, Any]] = []

    def _record_test(name: str, fn: Any) -> None:
        fn()
        results.append({"test": name, "status": "PASS"})

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)

        # ---------- 正向测试 1：英文图但中文提示词要求保持 en ----------
        def test_pos_en_with_zh_prompt() -> None:
            svg_labels = [
                {"svg_id": "t1", "source_text": "Approx. conc. (uM)", "anchor": [200, 60]},
                {"svg_id": "t2", "source_text": "Temp -2.5 oC, p < 0.05", "anchor": [450, 60]},
            ]
            case = {
                "case_id": "SYN-EN-01",
                "target_language": "en",
                "source_image": "figure.svg",
                "output_contract": {"required_fields": ["edited_figure", "label_audit", "generated_languages"]},
                "labels": [
                    {
                        "id": "L01",
                        "svg_id": "t1",
                        "location": "标题左",
                        "source_text": "Approx. conc. (uM)",
                        "target_text": "Approximate concentration (µM, in vitro)",
                        "bbox": [60, 30, 280, 56],
                        "font_size": 12,
                        "intended_correction": True,
                    },
                    {
                        "id": "L02",
                        "svg_id": "t2",
                        "location": "标题右",
                        "source_text": "Temp -2.5 oC, p < 0.05",
                        "target_text": "Temperature −2.5 °C (n = 5, p < 0.05)",
                        "bbox": [360, 30, 260, 56],
                        "font_size": 12,
                        "intended_correction": True,
                    },
                ],
            }
            zh_task = "请修正图中标签拼写和单位问题，输出语言版本必须保持英文，不要翻译成中文。"
            p = _run_svg_pipeline(tmp, "pos_en_zh_prompt", case, zh_task, svg_labels)
            vr = run_verification(
                p["inp"], p["manifest"], p["case"], p["plan"], p["layout"],
                p["audit"], p["result"], p["src_svg"], p["edited_svg"], None, None, None,
            )
            _assert(vr["overall_status"] == "PASS" and vr["exit_code"] == 0, f"EN test failed: {vr}")
            _assert(vr["target_language"] == "en", "target_language should remain en despite Chinese task prompt")
            svg_txt = read_text_auto(p["edited_svg"])[0]
            _assert("温度" not in svg_txt and "浓度" not in svg_txt, "Chinese leaked into English SVG!")

        _record_test("pos_01_english_figure_with_chinese_prompt", test_pos_en_with_zh_prompt)

        # ---------- 正向测试 2：bilingual 长标签智能换行 + 不拆单位/统计/化学式 ----------
        def test_pos_bilingual_long_labels() -> None:
            # 专项断言：智能换行绝不拆开 10 µM、p < 0.05、mean ± SD、kg·m⁻³、CO₂
            wrapped, _ = wrap_line_smart(
                "CO₂ flux (approximate, in vitro) 10 µM 3.2 kg·m⁻³ mean ± SD n = 5 p < 0.05 (a.u.)",
                max_width=155.0,
                font_size=12.0,
            )
            joined = "\n".join(wrapped)
            for atomic in ("CO₂", "10 µM", "3.2 kg·m⁻³", "mean ± SD", "n = 5", "p < 0.05", "(a.u.)"):
                _assert(atomic in joined, f"Smart wrap broke atomic token {atomic!r} in {wrapped!r}")

            svg_labels = [
                {"svg_id": "b1", "source_text": "CO2 flux", "anchor": [320, 75]},
            ]
            case = {
                "case_id": "SYN-BI-02",
                "target_language": "bilingual",
                "primary_language": "zh",
                "source_image": "figure.svg",
                "output_contract": {"required_fields": ["edited_figure", "label_audit"]},
                "labels": [
                    {
                        "id": "L01",
                        "svg_id": "b1",
                        "location": "顶部主标题",
                        "source_text": "CO2 flux",
                        "zh": "体外约 CO₂ 通量（3.2 kg·m⁻³，10 µM）",
                        "en": "CO₂ flux (approximate, in vitro, mean ± SD, n = 5, p < 0.05, a.u.)",
                        "bbox": [60, 20, 520, 110],
                        "font_size": 14,
                        "intended_correction": True,
                    }
                ],
            }
            p = _run_svg_pipeline(tmp, "pos_bilingual", case, "请制作中英双语标签图。", svg_labels)
            vr = run_verification(
                p["inp"], p["manifest"], p["case"], p["plan"], p["layout"],
                p["audit"], p["result"], p["src_svg"], p["edited_svg"], None, None, None,
            )
            _assert(vr["overall_status"] == "PASS" and vr["exit_code"] == 0, f"Bilingual test failed: {vr}")
            layout_obj = read_json_auto(p["layout"])[0]
            l0 = layout_obj["labels"][0]
            _assert(l0["secondary_font_size"] < l0["font_size"], "Secondary font size should be smaller than primary")

        _record_test("pos_02_bilingual_smart_wrap_and_hierarchy", test_pos_bilingual_long_labels)

        # ---------- 正向测试 3：纯中文错字/符号修正 ----------
        def test_pos_zh_correction() -> None:
            svg_labels = [
                {"svg_id": "z1", "source_text": "二氧化碳CO2浓度约25oC", "anchor": [320, 70]},
            ]
            case = {
                "case_id": "SYN-ZH-03",
                "target_language": "zh",
                "source_image": "figure.svg",
                "output_contract": {"required_fields": ["edited_figure", "label_audit"]},
                "labels": [
                    {
                        "id": "L01",
                        "svg_id": "z1",
                        "location": "标题",
                        "source_text": "二氧化碳CO2浓度约25oC",
                        "target_text": "二氧化碳 CO₂ 浓度约 25 °C（10 µM，−2.5 ± 0.3）",
                        "bbox": [80, 35, 480, 60],
                        "font_size": 14,
                        "intended_correction": True,
                    }
                ],
            }
            p = _run_svg_pipeline(tmp, "pos_zh", case, "仅输出中文版本并修正科学符号。", svg_labels)
            vr = run_verification(
                p["inp"], p["manifest"], p["case"], p["plan"], p["layout"],
                p["audit"], p["result"], p["src_svg"], p["edited_svg"], None, None, None,
            )
            _assert(vr["overall_status"] == "PASS" and vr["exit_code"] == 0, f"ZH test failed: {vr}")

        _record_test("pos_03_zh_typo_and_symbol_correction", test_pos_zh_correction)

        # ---------- 正向测试 4：密集标签碰撞检测与自动避让 ----------
        def test_pos_collision_avoidance() -> None:
            plan = {
                "case_id": "SYN-COL-04",
                "target_language": "en",
                "canvas": {"width": 640, "height": 360, "unit": "px"},
                "protected_regions": [{"name": "bar_peak", "bbox": [200, 120, 80, 100]}],
                "labels": [
                    {"id": "A", "target_text": "Control group", "bbox": [180, 100, 110, 28], "font_size": 12},
                    {"id": "B", "target_text": "Treatment group", "bbox": [190, 106, 120, 28], "font_size": 12},
                ],
            }
            rep_no_avoid = build_layout_report(plan=plan, apply_avoidance=False)
            _assert(rep_no_avoid["collision_count"] > 0 or rep_no_avoid["protected_overlap_count"] > 0, "Should detect initial collision/overlap")
            rep_avoid = build_layout_report(plan=plan, apply_avoidance=True)
            _assert(rep_avoid["collision_count"] == 0, f"Should resolve label collisions: {rep_avoid['after_avoidance']}")
            _assert(rep_avoid["protected_overlap_count"] == 0, f"Should resolve protected overlap: {rep_avoid['after_avoidance']}")
            moved = any(it["displacement_distance"] > 0 for it in rep_avoid["labels"])
            _assert(moved, "At least one label must be shifted")

        _record_test("pos_04_collision_detection_and_avoidance", test_pos_collision_avoidance)

        # ---------- 正向测试 5：位图提示词包 + PNG 尺寸读取 + 可选 PIL 叠字零污染 ----------
        def test_pos_raster_workflow() -> None:
            sub = tmp / "pos_raster"
            inp, work, out = sub / "input", sub / "work", sub / "output"
            inp.mkdir(parents=True)
            work.mkdir(parents=True)
            out.mkdir(parents=True)
            png_path = inp / "fig.png"
            _make_tiny_png(png_path, 320, 180)
            info = read_image_info(png_path)
            _assert(info["width"] == 320 and info["height"] == 180, f"Pure-stdlib PNG metadata mismatch: {info}")

            case = {
                "case_id": "SYN-RAS-05",
                "target_language": "en",
                "source_image": "fig.png",
                "output_contract": {"required_fields": ["edited_figure", "label_audit"]},
                "labels": [
                    {
                        "id": "L01",
                        "location": "左上角",
                        "source_text": "uM",
                        "target_text": "10 µM (n = 5)",
                        "bbox": [20, 20, 160, 40],
                        "erase_bbox": [18, 18, 164, 44],
                        "font_size": 14,
                        "intended_correction": True,
                    }
                ],
            }
            atomic_write_json(inp / "case.json", case)
            atomic_write_text(inp / "task.md", "Keep English only.")
            plan = inspect_case(inp, inp / "case.json", inp / "task.md", work, work / "label_plan.json", work / "input_manifest.json", out / "result.json")
            layout = build_layout_report(plan=plan, apply_avoidance=True)
            atomic_write_json(work / "layout_report.json", layout)
            pack = generate_prompt_pack(plan, layout, out)
            _assert((out / pack["prompt_json"]).is_file() and (out / pack["prompt_md"]).is_file(), "Prompt pack missing")
            pm_txt = read_text_auto(out / pack["prompt_md"])[0]
            _assert("U+00B5" in pm_txt and "10 µM (n = 5)" in pm_txt, "Prompt pack missing critical unicode lock")

            # 若安装 PIL 则额外测试叠字修补与目标框外零像素变化
            ov = apply_raster_overlay(png_path, out / "edited_fig.png", plan, layout)
            if ov.get("status") != "PIL_UNAVAILABLE":
                _assert(ov["outside_bbox_changed_pixels"] == 0, f"Outside pixels modified: {ov}")

        _record_test("pos_05_raster_prompt_pack_and_optional_pil", test_pos_raster_workflow)

        # ---------- 正向测试 6：UTF-16 & GB18030 对照表自动探测读取 + partial result.json ----------
        def test_pos_encodings_and_partial_result() -> None:
            sub = tmp / "pos_enc"
            inp, work, out = sub / "input", sub / "work", sub / "output"
            inp.mkdir(parents=True)
            work.mkdir(parents=True)
            out.mkdir(parents=True)
            # 写入 GB18030 对照表 CSV 与 UTF-16 case.json
            (inp / "glossary.csv").write_text("en,zh\nControl,对照组\nFlux,通量\n", encoding="gb18030")
            case = {
                "case_id": "SYN-ENC-06",
                "target_language": "bilingual",
                "glossary_file": "glossary.csv",
                "output_contract": {"required_fields": ["edited_figure", "label_audit", "extra_required_note"]},
                "labels": [{"id": "L01", "source_text": "Control", "bbox": [10, 10, 150, 50]}],
            }
            (inp / "case.json").write_text(json.dumps(case, ensure_ascii=False), encoding="utf-16")
            plan = inspect_case(inp, inp / "case.json", None, work, work / "label_plan.json", work / "input_manifest.json", out / "result.json")
            _assert(plan["labels"][0]["target_text"] == "对照组\nControl", f"Glossary merge failed: {plan['labels'][0]}")
            res_obj = read_json_auto(out / "result.json")[0]
            _assert(res_obj["status"] == "partial" and res_obj["case_id"] == "SYN-ENC-06", "Bad partial result.json")
            _assert("extra_required_note" in res_obj, "Missing output_contract key in partial result.json")

        _record_test("pos_06_utf16_gb18030_and_partial_result_contract", test_pos_encodings_and_partial_result)

        # ---------- 负向篡改拦截测试基准夹具 ----------
        base_svg_labels = [
            {"svg_id": "n1", "source_text": "Conc. uM", "anchor": [320, 70]},
        ]
        base_case = {
            "case_id": "NEG-BASE",
            "target_language": "en",
            "source_image": "figure.svg",
            "output_contract": {"required_fields": ["edited_figure", "label_audit"]},
            "labels": [
                {
                    "id": "L01",
                    "svg_id": "n1",
                    "location": "标题",
                    "source_text": "Conc. uM",
                    "target_text": "Approximate CO₂ concentration −2.5 µM (mean ± SD, p < 0.05, in vitro, 10 mL)",
                    "bbox": [40, 25, 560, 70],
                    "font_size": 12,
                    "intended_correction": True,
                }
            ],
        }

        def _expect_fail(name: str, mutate_fn: Any, expected_check: str) -> None:
            def _run() -> None:
                p = _run_svg_pipeline(tmp, f"neg_{name}", json.loads(json.dumps(base_case)), "Output English only.", base_svg_labels)
                obs_path = mutate_fn(p)
                vr = run_verification(
                    p["inp"], p["manifest"], p["case"], p["plan"], p["layout"],
                    p["audit"], p["result"], p["src_svg"], p["edited_svg"], None, None, obs_path,
                    strict_visual=True,
                )
                _assert(vr["exit_code"] != 0 and vr["overall_status"] == "FAIL", f"{name} unexpectedly passed! {vr}")
                _assert(expected_check in vr["failed_checks"], f"{name} expected {expected_check}, got {vr['failed_checks']}")
            _record_test(f"neg_{name}", _run)

        def _write_obs(p: Dict[str, Path], text: str) -> Path:
            op = p["work"] / "obs.json"
            atomic_write_json(op, {"labels": [{"id": "L01", "observed_text": text}]})
            return op

        # 1. 英文目标混入中文
        _expect_fail(
            "01_cjk_leak_into_en",
            lambda p: _write_obs(p, "近似 CO₂ concentration −2.5 µM (mean ± SD, p < 0.05, in vitro, 10 mL)"),
            "observed_language_strictness",
        )
        # 2. 漏掉 ± 符号
        _expect_fail(
            "02_missing_plus_minus",
            lambda p: _write_obs(p, "Approximate CO₂ concentration −2.5 µM (mean SD, p < 0.05, in vitro, 10 mL)"),
            "scientific_tokens_preservation",
        )
        # 3. 漏掉 p < 0.05
        _expect_fail(
            "03_missing_p_value",
            lambda p: _write_obs(p, "Approximate CO₂ concentration −2.5 µM (mean ± SD, in vitro, 10 mL)"),
            "scientific_tokens_preservation",
        )
        # 4. 删掉科学限定语 approximate
        _expect_fail(
            "04_dropped_qualifier_approximate",
            lambda p: _write_obs(p, "CO₂ concentration −2.5 µM (mean ± SD, p < 0.05, in vitro, 10 mL)"),
            "scientific_tokens_preservation",
        )
        # 5. 删掉科学限定语 in vitro
        _expect_fail(
            "05_dropped_qualifier_in_vitro",
            lambda p: _write_obs(p, "Approximate CO₂ concentration −2.5 µM (mean ± SD, p < 0.05, 10 mL)"),
            "scientific_tokens_preservation",
        )
        # 6. 单位词头错误 µM -> mM
        _expect_fail(
            "06_unit_prefix_uM_to_mM",
            lambda p: _write_obs(p, "Approximate CO₂ concentration −2.5 mM (mean ± SD, p < 0.05, in vitro, 10 mL)"),
            "scientific_tokens_preservation",
        )
        # 7. 单位大小写错误 mL -> ML
        _expect_fail(
            "07_unit_case_mL_to_ML",
            lambda p: _write_obs(p, "Approximate CO₂ concentration −2.5 µM (mean ± SD, p < 0.05, in vitro, 10 ML)"),
            "scientific_tokens_preservation",
        )
        # 8. 正负号翻转 −2.5 -> 2.5
        _expect_fail(
            "08_number_sign_flip",
            lambda p: _write_obs(p, "Approximate CO₂ concentration 2.5 µM (mean ± SD, p < 0.05, in vitro, 10 mL)"),
            "scientific_tokens_preservation",
        )
        # 9. 小数点漂移 0.05 -> 0.5
        _expect_fail(
            "09_decimal_shift",
            lambda p: _write_obs(p, "Approximate CO₂ concentration −2.5 µM (mean ± SD, p < 0.5, in vitro, 10 mL)"),
            "scientific_tokens_preservation",
        )
        # 10. 下标丢失 CO₂ -> CO2
        _expect_fail(
            "10_subscript_loss_CO2",
            lambda p: _write_obs(p, "Approximate CO2 concentration −2.5 µM (mean ± SD, p < 0.05, in vitro, 10 mL)"),
            "scientific_tokens_preservation",
        )
        # 11. 篡改非目标 SVG 颜色
        def _tamper_svg_color(p: Dict[str, Path]) -> None:
            txt = read_text_auto(p["edited_svg"])[0].replace("#1f77b4", "#ff0000")
            atomic_write_text(p["edited_svg"], txt)
            return None

        _expect_fail("11_tampered_nontext_svg_color", _tamper_svg_color, "non_target_svg_integrity")

        # 12. 篡改非目标 SVG 路径坐标
        def _tamper_svg_path(p: Dict[str, Path]) -> None:
            txt = read_text_auto(p["edited_svg"])[0].replace("420 120", "450 90")
            atomic_write_text(p["edited_svg"], txt)
            return None

        _expect_fail("12_tampered_nontext_svg_path", _tamper_svg_path, "non_target_svg_integrity")

        # 13. 篡改输入文件 SHA-256
        def _tamper_input(p: Dict[str, Path]) -> None:
            atomic_write_text(p["inp"] / "task.md", "TAMPERED INPUT")
            return None

        _expect_fail("13_tampered_input_sha256", _tamper_input, "input_immutability_sha256")

        # 14. 缺失 output_contract 键或额外语言产物声明
        def _tamper_result_contract(p: Dict[str, Path]) -> None:
            r = read_json_auto(p["result"])[0]
            r.pop("label_audit", None)
            r["generated_languages"] = ["en", "zh"]
            atomic_write_json(p["result"], r)
            return None

        _expect_fail("14_broken_result_contract_and_extra_lang", _tamper_result_contract, "result_json_contract")

        # 15. 删掉中英对照表映射（UNMAPPED_GLOSSARY）
        def test_neg_unmapped_glossary() -> None:
            sub = tmp / "neg_unmapped_glossary"
            inp, work, out = sub / "input", sub / "work", sub / "output"
            inp.mkdir(parents=True)
            work.mkdir(parents=True)
            out.mkdir(parents=True)
            case = {
                "case_id": "NEG-GLOSS",
                "target_language": "bilingual",
                "source_image": "figure.svg",
                "glossary": {},
                "labels": [{"id": "L01", "svg_id": "n1", "source_text": "UnmappedSpecializedTerm", "bbox": [20, 20, 200, 50]}],
            }
            _make_sample_svg(inp / "figure.svg", [{"svg_id": "n1", "source_text": "UnmappedSpecializedTerm", "anchor": [120, 45]}])
            atomic_write_json(inp / "case.json", case)
            plan = inspect_case(inp, inp / "case.json", None, work, work / "label_plan.json", work / "input_manifest.json", out / "result.json")
            _assert("L01" in plan["unmapped_label_ids"], "Unmapped glossary term must be flagged!")
            layout = build_layout_report(plan=plan)
            atomic_write_json(work / "layout_report.json", layout)
            vr = run_verification(inp, work / "input_manifest.json", inp / "case.json", work / "label_plan.json", work / "layout_report.json", None, out / "result.json", None, None, None, None, None)
            _assert(vr["exit_code"] != 0 and "glossary_completeness" in vr["failed_checks"], f"Unmapped glossary not caught: {vr}")

        _record_test("neg_15_unmapped_glossary_term", test_neg_unmapped_glossary)

        # 16. 排版重叠与越界被核验器拦截
        def test_neg_layout_collision_oob() -> None:
            sub = tmp / "neg_layout"
            inp, work, out = sub / "input", sub / "work", sub / "output"
            inp.mkdir(parents=True)
            work.mkdir(parents=True)
            out.mkdir(parents=True)
            case = {
                "case_id": "NEG-LAY",
                "target_language": "en",
                "canvas": {"width": 200, "height": 100, "unit": "px"},
                "labels": [
                    {"id": "L1", "target_text": "Alpha", "bbox": [10, 10, 120, 30], "font_size": 12},
                    {"id": "L2", "target_text": "Beta", "bbox": [15, 15, 220, 30], "font_size": 12},
                ],
            }
            atomic_write_json(inp / "case.json", case)
            plan = inspect_case(inp, inp / "case.json", None, work, work / "label_plan.json", work / "input_manifest.json", out / "result.json")
            layout = build_layout_report(plan=plan, apply_avoidance=False)
            atomic_write_json(work / "layout_report.json", layout)
            vr = run_verification(inp, work / "input_manifest.json", inp / "case.json", work / "label_plan.json", work / "layout_report.json", None, out / "result.json", None, None, None, None, None)
            _assert(vr["exit_code"] != 0 and "typography_and_collision_gate" in vr["failed_checks"], f"Collision/OOB not caught: {vr}")

        _record_test("neg_16_layout_collision_and_oob", test_neg_layout_collision_oob)

        # 17. 位图无视觉回读时 strict-visual 拦截（严禁假 PASS）
        def test_neg_raster_missing_visual_readback() -> None:
            sub = tmp / "neg_no_obs"
            inp, work, out = sub / "input", sub / "work", sub / "output"
            inp.mkdir(parents=True)
            work.mkdir(parents=True)
            out.mkdir(parents=True)
            png_path = inp / "fig.png"
            _make_tiny_png(png_path, 200, 120)
            case = {
                "case_id": "NEG-VIS",
                "target_language": "en",
                "source_image": "fig.png",
                "labels": [{"id": "L1", "source_text": "uM", "target_text": "10 µM", "bbox": [10, 10, 120, 30], "intended_correction": True}],
            }
            atomic_write_json(inp / "case.json", case)
            plan = inspect_case(inp, inp / "case.json", None, work, work / "label_plan.json", work / "input_manifest.json", out / "result.json")
            layout = build_layout_report(plan=plan)
            atomic_write_json(work / "layout_report.json", layout)
            vr = run_verification(
                inp, work / "input_manifest.json", inp / "case.json", work / "label_plan.json", work / "layout_report.json",
                None, out / "result.json", None, None, png_path, None, None, strict_visual=True,
            )
            _assert(vr["exit_code"] != 0 and "observed_verbatim_match" in vr["failed_checks"], f"Missing visual readback not caught: {vr}")

        _record_test("neg_17_missing_visual_readback_strict", test_neg_raster_missing_visual_readback)

    summary = {
        "total_tests": len(results),
        "passed": sum(1 for r in results if r["status"] == "PASS"),
        "failed": sum(1 for r in results if r["status"] != "PASS"),
        "tests": results,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(run_all_tests())
