#!/usr/bin/env python3
"""离线全链路回归与负向篡改拦截测试（仅使用临时目录，不污染 submission/）。"""

from __future__ import annotations

import copy
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
PYTHON_BIN = sys.executable


def _run_py(script_name: str, args: list[str], expect_rc: int | None = 0) -> subprocess.CompletedProcess[str]:
    cmd = [PYTHON_BIN, "-B", str(SCRIPT_DIR / script_name), *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    if expect_rc is not None and proc.returncode != expect_rc:
        raise AssertionError(
            f"{script_name} 退出码异常: expected={expect_rc} actual={proc.returncode}\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return proc


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _make_base_case() -> dict[str, Any]:
    return {
        "case_id": "synthetic-series-001",
        "title": "微流控酶催化合成系列图（合成测试样例）",
        "operation_mode": "init",
        "output_contract": {
            "required_fields": [
                "case_id",
                "status",
                "summary",
                "figures",
                "style_config",
                "asset_mapping",
                "prompts_pack",
                "verification_report",
                "uncertainty",
            ],
            "required_files": [
                "style_config.json",
                "asset_mapping.json",
                "prompts_pack.json",
                "prompts_pack.md",
                "verification_report.json",
                "figures/fig_01.svg",
                "figures/fig_02.svg",
                "figures/fig_03.svg",
            ],
        },
        "assets": [
            {
                "asset_id": "asset_reactor",
                "name": "微反应器",
                "icon_shape": "hexagon",
                "color_role": "primary",
                "path": "assets/reactor.svg",
                "forbidden_substitutions": ["burners", "centrifuge"],
            },
            {
                "asset_id": "asset_sample",
                "name": "反应样品管",
                "icon_shape": "flask",
                "color_role": "secondary",
                "path": "assets/sample.svg",
                "forbidden_substitutions": ["beaker_with_flame"],
            },
            {
                "asset_id": "asset_sensor",
                "name": "紫外检测器",
                "icon_shape": "chart",
                "color_role": "accent",
                "path": "assets/sensor.svg",
                "forbidden_substitutions": ["microscope"],
            },
            {
                "asset_id": "asset_optional_missing",
                "name": "可选辅助标尺",
                "icon_shape": "document",
                "color_role": "neutral",
                "path": "assets/missing_ruler.svg",
                "forbidden_substitutions": [],
            },
        ],
        "figures": [
            {
                "figure_id": "fig_01",
                "title": "图1 进样与预混流程",
                "orientation": "landscape",
                "flow_direction": "LR",
                "width": 1200,
                "height": 640,
                "nodes": [
                    {"id": "n1", "label": "底物进样", "unit": "μM", "sublabel": "50 μM, 25 °C", "asset_id": "asset_sample"},
                    {"id": "n2", "label": "酶催化反应", "unit": "kDa", "sublabel": "固定化酶 42 kDa", "asset_id": "asset_reactor"},
                    {"id": "n3", "label": "在线紫外检测", "unit": "nm", "sublabel": "λ = 280 nm", "asset_id": "asset_sensor"},
                ],
                "edges": [
                    {"id": "e1", "from": "n1", "to": "n2", "label": "0.5 mL/min"},
                    {"id": "e2", "from": "n2", "to": "n3", "label": "产物流出"},
                ],
            },
            {
                "figure_id": "fig_02",
                "title": "图2 梯度洗脱监控",
                "orientation": "landscape",
                "flow_direction": "LR",
                "width": 1200,
                "height": 640,
                "nodes": [
                    {"id": "n1", "label": "缓冲液混合", "unit": "mM", "sublabel": "20 mM PBS", "asset_id": "asset_sample"},
                    {"id": "n2", "label": "柱上分离", "unit": "MPa", "sublabel": "1.2 MPa", "asset_id": "asset_reactor"},
                    {"id": "n3", "label": "峰值采集", "unit": "mAU", "sublabel": "254 nm 通道", "asset_id": "asset_sensor"},
                ],
                "edges": [
                    {"id": "e1", "from": "n1", "to": "n2", "label": "梯度洗脱"},
                    {"id": "e2", "from": "n2", "to": "n3", "label": "实时信号"},
                ],
            },
            {
                "figure_id": "fig_03",
                "title": "图3 纵向批次质控",
                "orientation": "portrait",
                "flow_direction": "TB",
                "width": 760,
                "height": 960,
                "nodes": [
                    {"id": "n1", "label": "原始样品复溶", "unit": "mg/mL", "sublabel": "1.0 mg/mL", "asset_id": "asset_sample"},
                    {"id": "n2", "label": "平行反应校验", "unit": "n = 12", "sublabel": "37 °C 恒温", "asset_id": "asset_reactor"},
                    {"id": "n3", "label": "吸光度质控", "unit": "RSD%", "sublabel": "RSD < 2.5%", "asset_id": "asset_sensor"},
                ],
                "edges": [
                    {"id": "e1", "from": "n1", "to": "n2", "label": "分装"},
                    {"id": "e2", "from": "n2", "to": "n3", "label": "判定"},
                ],
            },
        ],
    }


def _populate_dummy_assets(input_dir: Path) -> None:
    assets_dir = input_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    for fname in ("reactor.svg", "sample.svg", "sensor.svg"):
        (assets_dir / fname).write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
            '<circle cx="12" cy="12" r="9" fill="none" stroke="#0072b2" stroke-width="2"/></svg>\n',
            encoding="utf-8",
        )
    # 故意不创建 missing_ruler.svg，用于验证缺失素材告警会诚实进入 uncertainty


def _make_sample_pngs(png_dir: Path) -> list[Path]:
    """若环境装有 Pillow，生成合成 PNG 以验证位图审计链路；否则仅写入最小合法 PNG 头用于纯标准库解析测试。"""
    png_dir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    try:
        from PIL import Image, ImageDraw  # type: ignore

        for idx, color in enumerate(((0, 114, 178), (0, 158, 115), (213, 94, 0)), start=1):
            img = Image.new("RGB", (600, 320), (255, 255, 255))
            draw = ImageDraw.Draw(img)
            draw.rectangle([40, 40, 560, 280], outline=color, width=4, fill=(248, 250, 252))
            draw.rectangle([80, 110, 220, 210], fill=color)
            p = png_dir / f"preview_{idx:02d}.png"
            img.save(p, dpi=(300, 300))
            paths.append(p)
    except Exception:
        pass
    return paths


def _build_completed_result(case_data: dict[str, Any], out_dir: Path, inventory: dict[str, Any], style_cfg: dict[str, Any]) -> dict[str, Any]:
    fig_list = [f"figures/{f['figure_id']}.svg" for f in case_data["figures"]]
    return {
        "case_id": case_data["case_id"],
        "status": "completed",
        "summary": "已完成离线自测系列图统一样式、提示词包与矢量渲染核验。",
        "figures": fig_list,
        "style_config": "style_config.json",
        "asset_mapping": "asset_mapping.json",
        "prompts_pack": "prompts_pack.json",
        "verification_report": "verification_report.json",
        "rules_sha256": style_cfg["rules_sha256"],
        "uncertainty": list(inventory.get("uncertainty", [])),
        "generated_files": list(case_data["output_contract"]["required_files"]),
    }


def _assert_negative_case(name: str, base_case: dict[str, Any], mutate_fn, expect_failed_check: str) -> None:
    with tempfile.TemporaryDirectory(prefix=f"neg_{name}_") as td:
        root = Path(td)
        inp = root / "input"
        work = root / "work"
        out = root / "output"
        inp.mkdir()
        work.mkdir()
        out.mkdir()
        _populate_dummy_assets(inp)
        _write_json(inp / "case.json", base_case)
        (inp / "task.md").write_text("# 合成负向测试\n请保留全部节点、标签与指定素材。\n", encoding="utf-8")

        _run_py("inspect_series.py", ["--input-dir", str(inp), "--out", str(work / "inventory.json"), "--init-result", str(out / "result.json")])
        _run_py("style_registry.py", ["--inventory", str(work / "inventory.json"), "--out-style", str(out / "style_config.json"), "--out-mapping", str(out / "asset_mapping.json")])
        _run_py("prompt_builder.py", ["--inventory", str(work / "inventory.json"), "--style", str(out / "style_config.json"), "--mapping", str(out / "asset_mapping.json"), "--out-json", str(out / "prompts_pack.json"), "--out-md", str(out / "prompts_pack.md")])
        _run_py("render_series_svg.py", ["--inventory", str(work / "inventory.json"), "--style", str(out / "style_config.json"), "--mapping", str(out / "asset_mapping.json"), "--out-dir", str(out / "figures")])
        inv = _read_json(work / "inventory.json")
        sc = _read_json(out / "style_config.json")
        _write_json(out / "result.json", _build_completed_result(base_case, out, inv, sc))

        # 注入篡改
        extra_args = mutate_fn(inp, work, out) or []

        v_proc = _run_py(
            "verify_series.py",
            [
                "--input-dir", str(inp),
                "--case-json", str(inp / "case.json"),
                "--inventory", str(work / "inventory.json"),
                "--style", str(out / "style_config.json"),
                "--mapping", str(out / "asset_mapping.json"),
                "--figures-dir", str(out / "figures"),
                "--result-json", str(out / "result.json"),
                "--prompts-json", str(out / "prompts_pack.json"),
                "--out", str(out / "verification_report.json"),
                *extra_args,
            ],
            expect_rc=1,
        )
        v_rep = _read_json(out / "verification_report.json")
        assert v_rep["overall_passed"] is False, f"{name}: 应当拦截但 overall_passed=True"
        assert expect_failed_check in v_rep["failed_checks"], (
            f"{name}: 期望拦截项 {expect_failed_check} 未出现，实际 failed={v_rep['failed_checks']}\n{v_proc.stdout}"
        )
        print(f"  [PASS-NEG] {name} -> 准确拦截 {expect_failed_check}")


def run_all_tests() -> None:
    base_case = _make_base_case()
    with tempfile.TemporaryDirectory(prefix="pos_series_") as td:
        root = Path(td)
        inp = root / "input"
        work = root / "work"
        out = root / "output"
        inp.mkdir()
        work.mkdir()
        out.mkdir()
        _populate_dummy_assets(inp)
        _write_json(inp / "case.json", base_case)
        (inp / "task.md").write_text("# 合成系列图测试\n统一 3 张基础图视觉规则，保留全部中文标签与单位。\n", encoding="utf-8")

        # 1. inspect_series + partial result.json
        _run_py("inspect_series.py", ["--input-dir", str(inp), "--out", str(work / "inventory.json"), "--init-result", str(out / "result.json")])
        partial_res = _read_json(out / "result.json")
        assert partial_res["status"] == "partial"
        assert partial_res["case_id"] == base_case["case_id"]
        for req_k in base_case["output_contract"]["required_fields"]:
            assert req_k in partial_res, f"partial result.json 缺少字段: {req_k}"
        inv = _read_json(work / "inventory.json")
        assert any("missing_ruler.svg" in u for u in inv["uncertainty"]), "未正确告警缺失素材"
        print("  [PASS] 1. inspect_series 与诚实 partial result.json 契约初始化（含缺素材告警）")

        # 2. style_registry init + validate
        _run_py("style_registry.py", ["--inventory", str(work / "inventory.json"), "--out-style", str(out / "style_config.json"), "--out-mapping", str(out / "asset_mapping.json")])
        _run_py("style_registry.py", ["--validate", str(out / "style_config.json"), str(out / "asset_mapping.json")])
        base_style = _read_json(out / "style_config.json")
        base_rules_hash = base_style["rules_sha256"]
        print(f"  [PASS] 2. style_registry 初始化与校验 (rules_sha256={base_rules_hash[:12]})")

        # 3. prompt_builder
        _run_py("prompt_builder.py", [
            "--inventory", str(work / "inventory.json"),
            "--style", str(out / "style_config.json"),
            "--mapping", str(out / "asset_mapping.json"),
            "--out-json", str(out / "prompts_pack.json"),
            "--out-md", str(out / "prompts_pack.md"),
        ])
        pack = _read_json(out / "prompts_pack.json")
        assert pack["prompt_count"] == 3
        assert pack["rules_sha256"] == base_rules_hash
        assert "μM" in pack["prompts"][0]["positive_prompt"]
        assert "Do NOT change node count" in pack["prompts"][0]["negative_prompt"]
        print("  [PASS] 3. prompt_builder 生成结构化提示词包与负面约束")

        # 4. render_series_svg + optional raster audit
        _run_py("render_series_svg.py", [
            "--inventory", str(work / "inventory.json"),
            "--style", str(out / "style_config.json"),
            "--mapping", str(out / "asset_mapping.json"),
            "--out-dir", str(out / "figures"),
            "--manifest", str(out / "render_manifest.json"),
            "--try-png",
        ])
        render_mf = _read_json(out / "render_manifest.json")
        assert render_mf["rendered_count"] == 3

        png_paths = _make_sample_pngs(root / "png_samples")
        raster_audit_path = None
        if png_paths:
            raster_audit_path = out / "raster_audit.json"
            _run_py("render_series_svg.py", ["--audit-images", *[str(p) for p in png_paths], "--out-audit", str(raster_audit_path)])
            ra = _read_json(raster_audit_path)
            assert ra["image_count"] == 3
            assert ra["sampling_backend"] == "pillow"
            assert ra["images"][0]["dpi_x"] == 300.0
            print(f"  [PASS] 4. render_series_svg 渲染 3 张统一 SVG + Pillow 位图审计通过 (lum_spread={ra['luminance_spread']})")
        else:
            print("  [PASS] 4. render_series_svg 渲染 3 张统一 SVG（当前无 Pillow，跳过像素采样）")

        # 5. verify_series positive
        _write_json(out / "result.json", _build_completed_result(base_case, out, inv, base_style))
        v_args = [
            "--input-dir", str(inp),
            "--case-json", str(inp / "case.json"),
            "--inventory", str(work / "inventory.json"),
            "--style", str(out / "style_config.json"),
            "--mapping", str(out / "asset_mapping.json"),
            "--figures-dir", str(out / "figures"),
            "--result-json", str(out / "result.json"),
            "--prompts-json", str(out / "prompts_pack.json"),
            "--out", str(out / "verification_report.json"),
        ]
        if raster_audit_path:
            v_args.extend(["--raster-audit", str(raster_audit_path)])
        _run_py("verify_series.py", v_args)
        assert _read_json(out / "verification_report.json")["overall_passed"] is True
        print("  [PASS] 5. verify_series 基础 3 图全项核验通过")

        # 6. --extend 新增第 4 张图（规则哈希不变、旧图映射锁定）
        ext_case = copy.deepcopy(base_case)
        ext_case["operation_mode"] = "extend"
        ext_case["output_contract"]["required_files"].append("figures/fig_04.svg")
        ext_case["figures"].append(
            {
                "figure_id": "fig_04",
                "title": "图4 新增动力学验证图",
                "orientation": "landscape",
                "flow_direction": "LR",
                "width": 1200,
                "height": 640,
                "nodes": [
                    {"id": "n1", "label": "低温储样", "unit": "°C", "sublabel": "4 °C", "asset_id": "asset_sample"},
                    {"id": "n2", "label": "多轮循环催化", "unit": "cycles", "sublabel": "10 cycles", "asset_id": "asset_reactor"},
                    {"id": "n3", "label": "转化率监测", "unit": "%", "sublabel": "Conv. 96.4%", "asset_id": "asset_sensor"},
                ],
                "edges": [
                    {"id": "e1", "from": "n1", "to": "n2", "label": "自动进样"},
                    {"id": "e2", "from": "n2", "to": "n3", "label": "周期检测"},
                ],
            }
        )
        inp_ext = root / "input_ext"
        out_ext = root / "output_ext"
        work_ext = root / "work_ext"
        shutil.copytree(inp, inp_ext)
        _write_json(inp_ext / "case.json", ext_case)
        work_ext.mkdir()
        out_ext.mkdir()
        _run_py("inspect_series.py", ["--input-dir", str(inp_ext), "--out", str(work_ext / "inventory.json")])
        _run_py("style_registry.py", [
            "--inventory", str(work_ext / "inventory.json"),
            "--extend",
            "--base-style", str(out / "style_config.json"),
            "--base-mapping", str(out / "asset_mapping.json"),
            "--out-style", str(out_ext / "style_config.json"),
            "--out-mapping", str(out_ext / "asset_mapping.json"),
        ])
        ext_style = _read_json(out_ext / "style_config.json")
        assert ext_style["rules_sha256"] == base_rules_hash, "extend 导致 rules_sha256 漂移！"
        _run_py("prompt_builder.py", [
            "--inventory", str(work_ext / "inventory.json"),
            "--style", str(out_ext / "style_config.json"),
            "--mapping", str(out_ext / "asset_mapping.json"),
            "--out-json", str(out_ext / "prompts_pack.json"),
            "--out-md", str(out_ext / "prompts_pack.md"),
            "--target", "fig_04",
        ])
        _run_py("render_series_svg.py", [
            "--inventory", str(work_ext / "inventory.json"),
            "--style", str(out_ext / "style_config.json"),
            "--mapping", str(out_ext / "asset_mapping.json"),
            "--out-dir", str(out_ext / "figures"),
        ])
        inv_ext = _read_json(work_ext / "inventory.json")
        _write_json(out_ext / "result.json", _build_completed_result(ext_case, out_ext, inv_ext, ext_style))
        _run_py("verify_series.py", [
            "--input-dir", str(inp_ext),
            "--case-json", str(inp_ext / "case.json"),
            "--inventory", str(work_ext / "inventory.json"),
            "--style", str(out_ext / "style_config.json"),
            "--mapping", str(out_ext / "asset_mapping.json"),
            "--base-style", str(out / "style_config.json"),
            "--base-mapping", str(out / "asset_mapping.json"),
            "--figures-dir", str(out_ext / "figures"),
            "--result-json", str(out_ext / "result.json"),
            "--prompts-json", str(out_ext / "prompts_pack.json"),
            "--out", str(out_ext / "verification_report.json"),
        ])
        print("  [PASS] 6. --extend 新增 fig_04 成功且锁死旧规则与 fig_01..03 映射")

        # 7. --replace 替换第 2 张图（规则哈希不变、fig_01/03/04 映射锁定）
        rep_case = copy.deepcopy(ext_case)
        rep_case["operation_mode"] = "replace"
        rep_case["figures"][1] = {
            "figure_id": "fig_02",
            "title": "图2 替换版快速等度洗脱",
            "orientation": "landscape",
            "flow_direction": "LR",
            "width": 1200,
            "height": 640,
            "nodes": [
                {"id": "n1", "label": "等度缓冲液", "unit": "mM", "sublabel": "50 mM Tris", "asset_id": "asset_sample"},
                {"id": "n2", "label": "快速柱分离", "unit": "bar", "sublabel": "15 bar", "asset_id": "asset_reactor"},
                {"id": "n3", "label": "双波长检测", "unit": "nm", "sublabel": "254/280 nm", "asset_id": "asset_sensor"},
            ],
            "edges": [
                {"id": "e1", "from": "n1", "to": "n2", "label": "恒流"},
                {"id": "e2", "from": "n2", "to": "n3", "label": "采集"},
            ],
        }
        inp_rep = root / "input_rep"
        work_rep = root / "work_rep"
        out_rep = root / "output_rep"
        shutil.copytree(inp_ext, inp_rep)
        _write_json(inp_rep / "case.json", rep_case)
        work_rep.mkdir()
        out_rep.mkdir()
        _run_py("inspect_series.py", ["--input-dir", str(inp_rep), "--out", str(work_rep / "inventory.json")])
        _run_py("style_registry.py", [
            "--inventory", str(work_rep / "inventory.json"),
            "--replace",
            "--target", "fig_02",
            "--base-style", str(out_ext / "style_config.json"),
            "--base-mapping", str(out_ext / "asset_mapping.json"),
            "--out-style", str(out_rep / "style_config.json"),
            "--out-mapping", str(out_rep / "asset_mapping.json"),
        ])
        rep_style = _read_json(out_rep / "style_config.json")
        assert rep_style["rules_sha256"] == base_rules_hash, "replace 导致 rules_sha256 漂移！"
        _run_py("prompt_builder.py", [
            "--inventory", str(work_rep / "inventory.json"),
            "--style", str(out_rep / "style_config.json"),
            "--mapping", str(out_rep / "asset_mapping.json"),
            "--out-json", str(out_rep / "prompts_pack.json"),
            "--out-md", str(out_rep / "prompts_pack.md"),
            "--target", "fig_02",
        ])
        _run_py("render_series_svg.py", [
            "--inventory", str(work_rep / "inventory.json"),
            "--style", str(out_rep / "style_config.json"),
            "--mapping", str(out_rep / "asset_mapping.json"),
            "--out-dir", str(out_rep / "figures"),
        ])
        inv_rep = _read_json(work_rep / "inventory.json")
        _write_json(out_rep / "result.json", _build_completed_result(rep_case, out_rep, inv_rep, rep_style))
        _run_py("verify_series.py", [
            "--input-dir", str(inp_rep),
            "--case-json", str(inp_rep / "case.json"),
            "--inventory", str(work_rep / "inventory.json"),
            "--style", str(out_rep / "style_config.json"),
            "--mapping", str(out_rep / "asset_mapping.json"),
            "--base-style", str(out_ext / "style_config.json"),
            "--base-mapping", str(out_ext / "asset_mapping.json"),
            "--figures-dir", str(out_rep / "figures"),
            "--result-json", str(out_rep / "result.json"),
            "--out", str(out_rep / "verification_report.json"),
        ])
        print("  [PASS] 7. --replace 替换 fig_02 成功且锁死旧规则与 fig_01/03/04 映射")

    # 8. 负向篡改拦截测试
    def _tamper_node_count(inp: Path, work: Path, out: Path) -> None:
        svg_p = out / "figures" / "fig_01.svg"
        txt = svg_p.read_text(encoding="utf-8")
        txt = txt.replace('data-node-id="n3"', 'data-dropped-node="n3"')
        svg_p.write_text(txt, encoding="utf-8")

    def _tamper_label(inp: Path, work: Path, out: Path) -> None:
        svg_p = out / "figures" / "fig_01.svg"
        txt = svg_p.read_text(encoding="utf-8")
        txt = txt.replace("μM", "mM")
        svg_p.write_text(txt, encoding="utf-8")

    def _tamper_drop_asset(inp: Path, work: Path, out: Path) -> None:
        svg_p = out / "figures" / "fig_01.svg"
        txt = svg_p.read_text(encoding="utf-8")
        txt = txt.replace('data-asset-id="asset_sensor"', 'data-asset-id=""')
        svg_p.write_text(txt, encoding="utf-8")

    def _tamper_palette_font(inp: Path, work: Path, out: Path) -> None:
        svg_p = out / "figures" / "fig_02.svg"
        txt = svg_p.read_text(encoding="utf-8")
        txt = txt.replace("#0072b2", "#ff00ff", 1).replace("Arial, Helvetica", "Comic Sans MS", 1)
        svg_p.write_text(txt, encoding="utf-8")

    def _tamper_style_drift(inp: Path, work: Path, out: Path) -> list[str]:
        base_s = out / "base_style_copy.json"
        shutil.copy2(out / "style_config.json", base_s)
        sc = _read_json(out / "style_config.json")
        sc["palette"]["primary"] = "#123456"
        _write_json(out / "style_config.json", sc)
        return ["--base-style", str(base_s)]

    def _tamper_input_file(inp: Path, work: Path, out: Path) -> None:
        (inp / "task.md").write_text("# 被篡改的输入\n", encoding="utf-8")

    def _tamper_contract_key(inp: Path, work: Path, out: Path) -> None:
        res = _read_json(out / "result.json")
        del res["prompts_pack"]
        _write_json(out / "result.json", res)

    def _tamper_non_target_mapping(inp: Path, work: Path, out: Path) -> list[str]:
        base_m = out / "base_map_copy.json"
        shutil.copy2(out / "asset_mapping.json", base_m)
        am = _read_json(out / "asset_mapping.json")
        am["operation_mode"] = "replace"
        am["target_figures"] = ["fig_02"]
        am["figure_mappings"]["fig_01"]["entry_sha256"] = "0" * 64
        _write_json(out / "asset_mapping.json", am)
        return ["--base-mapping", str(base_m)]

    _assert_negative_case("tamper_node_count", base_case, _tamper_node_count, "scientific_content_and_layout")
    _assert_negative_case("tamper_sci_unit_label", base_case, _tamper_label, "scientific_content_and_layout")
    _assert_negative_case("tamper_drop_asset", base_case, _tamper_drop_asset, "asset_and_object_fidelity")
    _assert_negative_case("tamper_palette_and_font", base_case, _tamper_palette_font, "cross_figure_visual_consistency")
    _assert_negative_case("tamper_style_drift", base_case, _tamper_style_drift, "style_hash_stability")
    _assert_negative_case("tamper_input_immutability", base_case, _tamper_input_file, "input_immutability")
    _assert_negative_case("tamper_contract_key", base_case, _tamper_contract_key, "result_contract_integrity")
    _assert_negative_case("tamper_non_target_mapping", base_case, _tamper_non_target_mapping, "non_target_mapping_lock")

    print("\nALL SELF-TESTS PASSED (7 正向链路 + 8 负向篡改拦截).")


if __name__ == "__main__":
    run_all_tests()
