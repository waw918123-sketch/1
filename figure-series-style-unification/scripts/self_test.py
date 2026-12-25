#!/usr/bin/env python3
"""离线全链路回归与负向篡改拦截测试（仅使用临时目录，不污染 submission/）。"""

from __future__ import annotations

import base64
import copy
import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
PYTHON_BIN = sys.executable

# 1x1 合法蓝色 PNG（纯字节常量，避免测试硬依赖 Pillow）
TINY_PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPj/HwADBwIAMCbHYQAAAABJRU5ErkJggg=="
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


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
        "case_id": "synthetic-series-001", "title": "微流控酶催化合成系列图（合成测试样例）", "operation_mode": "init",
        "output_contract": {
            "required_fields": ["case_id", "status", "summary", "figures", "style_config", "asset_mapping", "prompts_pack", "verification_report", "uncertainty"],
            "required_files": ["style_config.json", "asset_mapping.json", "prompts_pack.json", "prompts_pack.md", "verification_report.json", "figures/fig_01.svg", "figures/fig_02.svg", "figures/fig_03.svg"],
        },
        "assets": [
            {"asset_id": "asset_reactor", "name": "微反应器", "icon_shape": "hexagon", "color_role": "primary", "path": "assets/reactor.svg", "forbidden_substitutions": ["burners", "centrifuge"]},
            {"asset_id": "asset_sample", "name": "反应样品管", "icon_shape": "flask", "color_role": "secondary", "path": "assets/sample.svg", "forbidden_substitutions": ["beaker_with_flame"]},
            {"asset_id": "asset_sensor", "name": "紫外检测器", "icon_shape": "chart", "color_role": "accent", "path": "assets/sensor.svg", "forbidden_substitutions": ["microscope"]},
            {"asset_id": "asset_optional_missing", "name": "可选辅助标尺", "icon_shape": "document", "color_role": "neutral", "path": "assets/missing_ruler.svg", "forbidden_substitutions": []},
        ],
        "figures": [
            {"figure_id": "fig_01", "title": "图1 进样与预混流程", "orientation": "landscape", "flow_direction": "LR", "width": 1200, "height": 640,
             "nodes": [{"id": "n1", "label": "底物进样", "unit": "μM", "sublabel": "50 μM, 25 °C", "asset_id": "asset_sample"}, {"id": "n2", "label": "酶催化反应", "unit": "kDa", "sublabel": "固定化酶 42 kDa", "asset_id": "asset_reactor"}, {"id": "n3", "label": "在线紫外检测", "unit": "nm", "sublabel": "λ = 280 nm", "asset_id": "asset_sensor"}],
             "edges": [{"id": "e1", "from": "n1", "to": "n2", "label": "0.5 mL/min"}, {"id": "e2", "from": "n2", "to": "n3", "label": "产物流出"}]},
            {"figure_id": "fig_02", "title": "图2 梯度洗脱监控", "orientation": "landscape", "flow_direction": "LR", "width": 1200, "height": 640,
             "nodes": [{"id": "n1", "label": "缓冲液混合", "unit": "mM", "sublabel": "20 mM PBS", "asset_id": "asset_sample"}, {"id": "n2", "label": "柱上分离", "unit": "MPa", "sublabel": "1.2 MPa", "asset_id": "asset_reactor"}, {"id": "n3", "label": "峰值采集", "unit": "mAU", "sublabel": "254 nm 通道", "asset_id": "asset_sensor"}],
             "edges": [{"id": "e1", "from": "n1", "to": "n2", "label": "梯度洗脱"}, {"id": "e2", "from": "n2", "to": "n3", "label": "实时信号"}]},
            {"figure_id": "fig_03", "title": "图3 纵向批次质控", "orientation": "portrait", "flow_direction": "TB", "width": 760, "height": 960,
             "nodes": [{"id": "n1", "label": "原始样品复溶", "unit": "mg/mL", "sublabel": "1.0 mg/mL", "asset_id": "asset_sample"}, {"id": "n2", "label": "平行反应校验", "unit": "n = 12", "sublabel": "37 °C 恒温", "asset_id": "asset_reactor"}, {"id": "n3", "label": "吸光度质控", "unit": "RSD%", "sublabel": "RSD < 2.5%", "asset_id": "asset_sensor"}],
             "edges": [{"id": "e1", "from": "n1", "to": "n2", "label": "分装"}, {"id": "e2", "from": "n2", "to": "n3", "label": "判定"}]},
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
        _run_py("render_series_svg.py", ["--input-dir", str(inp), "--inventory", str(work / "inventory.json"), "--style", str(out / "style_config.json"), "--mapping", str(out / "asset_mapping.json"), "--out-dir", str(out / "figures")])
        inv = _read_json(work / "inventory.json")
        sc = _read_json(out / "style_config.json")
        _write_json(out / "result.json", _build_completed_result(base_case, out, inv, sc))

        # 注入篡改
        extra_args = mutate_fn(inp, work, out) or []

        v_proc = _run_py("verify_series.py", ["--input-dir", str(inp), "--case-json", str(inp / "case.json"), "--inventory", str(work / "inventory.json"), "--style", str(out / "style_config.json"), "--mapping", str(out / "asset_mapping.json"), "--figures-dir", str(out / "figures"), "--result-json", str(out / "result.json"), "--prompts-json", str(out / "prompts_pack.json"), "--out", str(out / "verification_report.json"), *extra_args], expect_rc=1)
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
        _run_py("prompt_builder.py", ["--inventory", str(work / "inventory.json"), "--style", str(out / "style_config.json"), "--mapping", str(out / "asset_mapping.json"), "--out-json", str(out / "prompts_pack.json"), "--out-md", str(out / "prompts_pack.md")])
        pack = _read_json(out / "prompts_pack.json")
        assert pack["prompt_count"] == 3
        assert pack["rules_sha256"] == base_rules_hash
        assert "μM" in pack["prompts"][0]["positive_prompt"]
        assert "Do NOT change node count" in pack["prompts"][0]["negative_prompt"]
        print("  [PASS] 3. prompt_builder 生成结构化提示词包与负面约束")

        # 4. render_series_svg（默认真实内联 SVG 素材）+ optional raster audit
        _run_py("render_series_svg.py", ["--input-dir", str(inp), "--inventory", str(work / "inventory.json"), "--style", str(out / "style_config.json"), "--mapping", str(out / "asset_mapping.json"), "--out-dir", str(out / "figures"), "--manifest", str(out / "render_manifest.json"), "--try-png"])
        render_mf = _read_json(out / "render_manifest.json")
        assert render_mf["rendered_count"] == 3
        fig1_txt = (out / "figures" / "fig_01.svg").read_text(encoding="utf-8")
        assert 'data-asset-embedded="svg"' in fig1_txt, "默认应真实内联 SVG 素材"
        assert "ns0:" not in fig1_txt, "内联 SVG 不应含 ns0: 命名空间污染"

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
        v_args = ["--input-dir", str(inp), "--case-json", str(inp / "case.json"), "--inventory", str(work / "inventory.json"), "--style", str(out / "style_config.json"), "--mapping", str(out / "asset_mapping.json"), "--figures-dir", str(out / "figures"), "--result-json", str(out / "result.json"), "--prompts-json", str(out / "prompts_pack.json"), "--out", str(out / "verification_report.json")]
        if raster_audit_path:
            v_args.extend(["--raster-audit", str(raster_audit_path)])
        _run_py("verify_series.py", v_args)
        assert _read_json(out / "verification_report.json")["overall_passed"] is True
        print("  [PASS] 5. verify_series 基础 3 图全项核验通过")

        # 6. --extend 新增第 4 张图（规则哈希不变、旧图映射锁定）
        ext_case = copy.deepcopy(base_case)
        ext_case["operation_mode"] = "extend"
        ext_case["output_contract"]["required_files"].append("figures/fig_04.svg")
        ext_case["figures"].append({
            "figure_id": "fig_04", "title": "图4 新增动力学验证图", "orientation": "landscape", "flow_direction": "LR", "width": 1200, "height": 640,
            "nodes": [{"id": "n1", "label": "低温储样", "unit": "°C", "sublabel": "4 °C", "asset_id": "asset_sample"}, {"id": "n2", "label": "多轮循环催化", "unit": "cycles", "sublabel": "10 cycles", "asset_id": "asset_reactor"}, {"id": "n3", "label": "转化率监测", "unit": "%", "sublabel": "Conv. 96.4%", "asset_id": "asset_sensor"}],
            "edges": [{"id": "e1", "from": "n1", "to": "n2", "label": "自动进样"}, {"id": "e2", "from": "n2", "to": "n3", "label": "周期检测"}],
        })
        inp_ext, out_ext, work_ext = root / "input_ext", root / "output_ext", root / "work_ext"
        shutil.copytree(inp, inp_ext)
        _write_json(inp_ext / "case.json", ext_case)
        work_ext.mkdir(); out_ext.mkdir()
        _run_py("inspect_series.py", ["--input-dir", str(inp_ext), "--out", str(work_ext / "inventory.json")])
        _run_py("style_registry.py", ["--inventory", str(work_ext / "inventory.json"), "--extend", "--base-style", str(out / "style_config.json"), "--base-mapping", str(out / "asset_mapping.json"), "--out-style", str(out_ext / "style_config.json"), "--out-mapping", str(out_ext / "asset_mapping.json")])
        ext_style = _read_json(out_ext / "style_config.json")
        assert ext_style["rules_sha256"] == base_rules_hash, "extend 导致 rules_sha256 漂移！"
        _run_py("prompt_builder.py", ["--inventory", str(work_ext / "inventory.json"), "--style", str(out_ext / "style_config.json"), "--mapping", str(out_ext / "asset_mapping.json"), "--out-json", str(out_ext / "prompts_pack.json"), "--out-md", str(out_ext / "prompts_pack.md"), "--target", "fig_04"])
        _run_py("render_series_svg.py", ["--input-dir", str(inp_ext), "--inventory", str(work_ext / "inventory.json"), "--style", str(out_ext / "style_config.json"), "--mapping", str(out_ext / "asset_mapping.json"), "--out-dir", str(out_ext / "figures")])
        inv_ext = _read_json(work_ext / "inventory.json")
        _write_json(out_ext / "result.json", _build_completed_result(ext_case, out_ext, inv_ext, ext_style))
        _run_py("verify_series.py", ["--input-dir", str(inp_ext), "--case-json", str(inp_ext / "case.json"), "--inventory", str(work_ext / "inventory.json"), "--style", str(out_ext / "style_config.json"), "--mapping", str(out_ext / "asset_mapping.json"), "--base-style", str(out / "style_config.json"), "--base-mapping", str(out / "asset_mapping.json"), "--figures-dir", str(out_ext / "figures"), "--result-json", str(out_ext / "result.json"), "--prompts-json", str(out_ext / "prompts_pack.json"), "--out", str(out_ext / "verification_report.json")])
        print("  [PASS] 6. --extend 新增 fig_04 成功且锁死旧规则与 fig_01..03 映射")

        # 7. --replace 替换第 2 张图（规则哈希不变、fig_01/03/04 映射锁定）
        rep_case = copy.deepcopy(ext_case)
        rep_case["operation_mode"] = "replace"
        rep_case["figures"][1] = {
            "figure_id": "fig_02", "title": "图2 替换版快速等度洗脱", "orientation": "landscape", "flow_direction": "LR", "width": 1200, "height": 640,
            "nodes": [{"id": "n1", "label": "等度缓冲液", "unit": "mM", "sublabel": "50 mM Tris", "asset_id": "asset_sample"}, {"id": "n2", "label": "快速柱分离", "unit": "bar", "sublabel": "15 bar", "asset_id": "asset_reactor"}, {"id": "n3", "label": "双波长检测", "unit": "nm", "sublabel": "254/280 nm", "asset_id": "asset_sensor"}],
            "edges": [{"id": "e1", "from": "n1", "to": "n2", "label": "恒流"}, {"id": "e2", "from": "n2", "to": "n3", "label": "采集"}],
        }
        inp_rep, work_rep, out_rep = root / "input_rep", root / "work_rep", root / "output_rep"
        shutil.copytree(inp_ext, inp_rep)
        _write_json(inp_rep / "case.json", rep_case)
        work_rep.mkdir(); out_rep.mkdir()
        _run_py("inspect_series.py", ["--input-dir", str(inp_rep), "--out", str(work_rep / "inventory.json")])
        _run_py("style_registry.py", ["--inventory", str(work_rep / "inventory.json"), "--replace", "--target", "fig_02", "--base-style", str(out_ext / "style_config.json"), "--base-mapping", str(out_ext / "asset_mapping.json"), "--out-style", str(out_rep / "style_config.json"), "--out-mapping", str(out_rep / "asset_mapping.json")])
        rep_style = _read_json(out_rep / "style_config.json")
        assert rep_style["rules_sha256"] == base_rules_hash, "replace 导致 rules_sha256 漂移！"
        _run_py("prompt_builder.py", ["--inventory", str(work_rep / "inventory.json"), "--style", str(out_rep / "style_config.json"), "--mapping", str(out_rep / "asset_mapping.json"), "--out-json", str(out_rep / "prompts_pack.json"), "--out-md", str(out_rep / "prompts_pack.md"), "--target", "fig_02"])
        _run_py("render_series_svg.py", ["--input-dir", str(inp_rep), "--inventory", str(work_rep / "inventory.json"), "--style", str(out_rep / "style_config.json"), "--mapping", str(out_rep / "asset_mapping.json"), "--out-dir", str(out_rep / "figures")])
        inv_rep = _read_json(work_rep / "inventory.json")
        _write_json(out_rep / "result.json", _build_completed_result(rep_case, out_rep, inv_rep, rep_style))
        _run_py("verify_series.py", ["--input-dir", str(inp_rep), "--case-json", str(inp_rep / "case.json"), "--inventory", str(work_rep / "inventory.json"), "--style", str(out_rep / "style_config.json"), "--mapping", str(out_rep / "asset_mapping.json"), "--base-style", str(out_ext / "style_config.json"), "--base-mapping", str(out_ext / "asset_mapping.json"), "--figures-dir", str(out_rep / "figures"), "--result-json", str(out_rep / "result.json"), "--out", str(out_rep / "verification_report.json")])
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

    # 9. v2 正向压测：series_forge.py --auto 乱序目录 + 参考图提色 + 真实 SVG/PNG 素材内联 + 既有 SVG 归一化重写 + 审计/联系表/色卡
    has_pil = importlib.util.find_spec("PIL") is not None
    has_mpl = importlib.util.find_spec("matplotlib") is not None
    with tempfile.TemporaryDirectory(prefix="v2_forge_") as td:
        root = Path(td)
        inp = root / "messy_input"
        work = root / "work"
        out = root / "output"
        (inp / "meta").mkdir(parents=True)
        (inp / "docs").mkdir(parents=True)
        (inp / "refs").mkdir(parents=True)
        (inp / "raw_figs").mkdir(parents=True)
        (inp / "assets").mkdir(parents=True)

        # 构造杂乱颜色/字体/线宽/箭头的既有 SVG，保留 μM / mM / n = 8 科学标签与尖角 rect (rx=0)
        messy_svg_a = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="820" height="460" viewBox="0 0 820 460">\n'
            '  <defs><marker id="oldArrowA" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto">'
            '<path d="M 0 0 L 10 5 L 0 10 z" fill="#ff33aa"/></marker></defs>\n'
            '  <rect x="0" y="0" width="820" height="460" rx="0" fill="#fcfcfc"/>\n'
            '  <g data-node-id="n1" data-asset-id="asset_probe" data-label="低浓度样品 50 μM">'
            '<rect x="60" y="140" width="240" height="140" rx="17" fill="#ffeeee" stroke="#cc1122" stroke-width="3.2"/>'
            '<text x="180" y="218" text-anchor="middle" font-family="Comic Sans MS" font-size="19" fill="#220011">低浓度样品 50 μM</text></g>\n'
            '  <g data-node-id="n2" data-asset-id="asset_chip" data-label="高浓度对照 2 mM (n = 8)">'
            '<rect x="490" y="140" width="260" height="140" rx="5" fill="#eeffee" stroke="#119944" stroke-width="2.7"/>'
            '<text x="620" y="218" text-anchor="middle" font-family="Times New Roman" font-size="14" fill="#002211">高浓度对照 2 mM (n = 8)</text></g>\n'
            '  <line x1="300" y1="210" x2="490" y2="210" stroke="#ff33aa" stroke-width="2.9" marker-end="url(#oldArrowA)" '
            'data-edge-id="e1" data-from="n1" data-to="n2" data-label="梯度稀释"/>\n'
            '  <text x="395" y="196" text-anchor="middle" font-family="Verdana" font-size="11" fill="#444444">梯度稀释</text>\n'
            '</svg>\n'
        )
        messy_svg_b = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="520" height="720" viewBox="0 0 520 720">\n'
            '  <defs><marker id="oldArrowB" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto">'
            '<path d="M 0 0 L 10 5 L 0 10 z" fill="#1144ee"/></marker></defs>\n'
            '  <rect x="0" y="0" width="520" height="720" fill="#fafafa"/>\n'
            '  <rect x="110" y="90" width="300" height="140" rx="21" fill="#eef4ff" stroke="#1144ee" stroke-width="4.0"/>\n'
            '  <text x="260" y="168" text-anchor="middle" font-family="Courier New" font-size="17" fill="#111133">上清液 37 °C</text>\n'
            '  <line x1="260" y1="230" x2="260" y2="410" stroke="#1144ee" stroke-width="2.2" marker-end="url(#oldArrowB)"/>\n'
            '  <rect x="110" y="410" width="300" height="140" rx="11" fill="#fff7e6" stroke="#dd7700" stroke-width="2.5"/>\n'
            '  <text x="260" y="488" text-anchor="middle" font-family="Georgia" font-size="15" fill="#331100">检测阈值 0.25 μM</text>\n'
            '</svg>\n'
        )
        (inp / "raw_figs" / "fig_a.svg").write_text(messy_svg_a, encoding="utf-8")
        (inp / "raw_figs" / "fig_b.svg").write_text(messy_svg_b, encoding="utf-8")
        # SVG 素材（故意使用非色板颜色与线宽 3.1，校验自动清洗重着色）
        (inp / "assets" / "probe.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
            '<polygon points="12,2 22,12 12,22 2,12" fill="#ffee00" stroke="#aa2299" stroke-width="3.1"/></svg>\n',
            encoding="utf-8",
        )
        # PNG 位图素材
        (inp / "assets" / "chip.png").write_bytes(TINY_PNG_BYTES)
        # 参考图（含 PIL 时合成高饱和色块图；无 PIL 时写入合法最小 PNG 测试回退分支）
        ref_path = inp / "refs" / "style_ref.png"
        if has_pil:
            from PIL import Image, ImageDraw  # type: ignore

            rim = Image.new("RGB", (320, 200), (255, 255, 255))
            rdraw = ImageDraw.Draw(rim)
            rdraw.rectangle([16, 20, 106, 180], fill=(20, 95, 160))
            rdraw.rectangle([120, 20, 205, 180], fill=(20, 150, 110))
            rdraw.rectangle([220, 20, 304, 180], fill=(215, 95, 20))
            rim.save(ref_path)
        else:
            ref_path.write_bytes(TINY_PNG_BYTES)

        disordered_case = {
            "case_id": "v2-disordered-001", "title": "乱序目录既有 SVG 归一化与真实素材内联",
            "output_contract": {
                "required_fields": ["case_id", "status", "summary", "figures", "style_config", "asset_mapping", "prompts_pack", "style_audit", "verification_report", "uncertainty"],
                "required_files": ["style_config.json", "asset_mapping.json", "prompts_pack.json", "prompts_pack.md", "style_audit.json", "style_audit.md", "verification_report.json", "custom_figs/fig_a.svg", "custom_figs/fig_b.svg"],
            },
            "assets": [
                {"asset_id": "asset_probe", "name": "光学探针", "path": "assets/probe.svg", "color_role": "primary", "icon_shape": "diamond"},
                {"asset_id": "asset_chip", "name": "微流控芯片", "path": "assets/chip.png", "color_role": "secondary", "icon_shape": "rounded_rect"},
            ],
            "figures": [
                {"figure_id": "fig_a", "title": "图A 稀释对比", "source_file": "raw_figs/fig_a.svg", "output_filename": "fig_a.svg", "orientation": "landscape", "required_assets": ["asset_probe", "asset_chip"], "required_labels": ["低浓度样品 50 μM", "高浓度对照 2 mM (n = 8)", "梯度稀释"]},
                {"figure_id": "fig_b", "title": "图B 纵向检测", "source_file": "raw_figs/fig_b.svg", "output_filename": "fig_b.svg", "orientation": "portrait", "required_assets": ["asset_probe"], "required_labels": ["上清液 37 °C", "检测阈值 0.25 μM"]},
            ],
        }
        _write_json(inp / "meta" / "my_case.json", disordered_case)
        (inp / "docs" / "brief.md").write_text("# 乱序目录测试\n请保持全部原始科学文本和方向。\n", encoding="utf-8")

        _run_py("series_forge.py", ["--auto", "--input-dir", str(inp), "--work-dir", str(work), "--out-dir", str(out)])
        v2_res = _read_json(out / "result.json")
        v2_style = _read_json(out / "style_config.json")
        v2_audit = _read_json(out / "style_audit.json")
        assert v2_res["status"] == "completed", f"v2 forge 应 completed: {v2_res}"
        assert v2_res["case_id"] == "v2-disordered-001"
        assert v2_audit["off_palette_color_count"] == 0, f"归一化后不应残留色板外颜色: {v2_audit}"
        assert v2_audit["font_unified_all"] is True
        assert v2_audit["marker_unified_all"] is True
        out_fa = (out / "custom_figs" / "fig_a.svg").read_text(encoding="utf-8")
        out_fb = (out / "custom_figs" / "fig_b.svg").read_text(encoding="utf-8")
        assert 'data-asset-embedded="svg"' in out_fa and 'data-asset-embedded="raster_data_uri"' in out_fa
        assert "低浓度样品 50 μM" in out_fa and "高浓度对照 2 mM (n = 8)" in out_fa
        assert "上清液 37 °C" in out_fb and "检测阈值 0.25 μM" in out_fb
        assert "ns0:" not in out_fa and "ns0:" not in out_fb
        if has_pil:
            assert v2_style["palette_source"].startswith("extracted_from_reference"), f"有 PIL 且有参考图应提取主色板: {v2_style['palette_source']}"
            assert (out / "palette_swatch.png").is_file() and (out / "palette_swatch.png").stat().st_size > 1000
            assert (out / "series_contact_sheet.png").is_file() and (out / "series_contact_sheet.png").stat().st_size > 1000
        else:
            assert v2_style["palette_source"] == "default_okabe_ito_scientific"
        if has_mpl:
            assert v2_audit["render_status"]["png_count"] == 2
            assert (out / "custom_figs" / "fig_a.png").is_file() and (out / "custom_figs" / "fig_a.png").stat().st_size > 2000
            assert (out / "custom_figs" / "fig_b.png").is_file() and (out / "custom_figs" / "fig_b.png").stat().st_size > 2000
        # 简化版 verify_series.py 自动发现模式核验
        _run_py("verify_series.py", ["--input-dir", str(inp), "--out-dir", str(out), "--work-dir", str(work)])
        print(
            f"  [PASS] 8. series_forge.py --auto 乱序目录/提色/素材内联/既有SVG归一化/审计通过 "
            f"(PIL={has_pil}, MPL={has_mpl}, palette={v2_style['palette_source']})"
        )

        # 10. series_forge.py --extend / --replace / --audit-only（非目标 SVG 字节零漂移）
        sha_fa_before = _sha256(out / "custom_figs" / "fig_a.svg")
        sha_fb_before = _sha256(out / "custom_figs" / "fig_b.svg")

        inp_ext2 = root / "messy_ext"
        out_ext2 = root / "out_ext2"
        work_ext2 = root / "work_ext2"
        shutil.copytree(inp, inp_ext2)
        ext2_case = copy.deepcopy(disordered_case)
        ext2_case["output_contract"]["required_files"].append("custom_figs/fig_c.svg")
        ext2_case["figures"].append({
            "figure_id": "fig_c", "title": "图C 新增复用图", "output_filename": "fig_c.svg", "orientation": "landscape", "flow_direction": "LR", "width": 1000, "height": 540,
            "nodes": [{"id": "n1", "label": "探针校准", "unit": "μM", "asset_id": "asset_probe"}, {"id": "n2", "label": "芯片上样", "unit": "mM", "asset_id": "asset_chip"}],
            "edges": [{"id": "e1", "from": "n1", "to": "n2", "label": "进样"}],
        })
        _write_json(inp_ext2 / "meta" / "my_case.json", ext2_case)
        _run_py("series_forge.py", ["--extend", "--input-dir", str(inp_ext2), "--work-dir", str(work_ext2), "--out-dir", str(out_ext2), "--base-style", str(out / "style_config.json"), "--base-mapping", str(out / "asset_mapping.json"), "--base-figures-dir", str(out / "custom_figs")])
        assert _read_json(out_ext2 / "style_config.json")["rules_sha256"] == v2_style["rules_sha256"]
        assert _sha256(out_ext2 / "custom_figs" / "fig_a.svg") == sha_fa_before, "extend 不得改动 fig_a.svg 字节"
        assert _sha256(out_ext2 / "custom_figs" / "fig_b.svg") == sha_fb_before, "extend 不得改动 fig_b.svg 字节"

        inp_rep2, out_rep2, work_rep2 = root / "messy_rep", root / "out_rep2", root / "work_rep2"
        shutil.copytree(inp_ext2, inp_rep2)
        rep2_case = copy.deepcopy(ext2_case)
        rep2_case["figures"][2]["nodes"][1]["label"] = "芯片复测"
        _write_json(inp_rep2 / "meta" / "my_case.json", rep2_case)
        _run_py("series_forge.py", ["--replace", "--target", "fig_c", "--input-dir", str(inp_rep2), "--work-dir", str(work_rep2), "--out-dir", str(out_rep2), "--base-style", str(out_ext2 / "style_config.json"), "--base-mapping", str(out_ext2 / "asset_mapping.json"), "--base-figures-dir", str(out_ext2 / "custom_figs")])
        assert _read_json(out_rep2 / "style_config.json")["rules_sha256"] == v2_style["rules_sha256"]
        assert _sha256(out_rep2 / "custom_figs" / "fig_a.svg") == sha_fa_before
        assert _sha256(out_rep2 / "custom_figs" / "fig_b.svg") == sha_fb_before
        assert "芯片复测" in (out_rep2 / "custom_figs" / "fig_c.svg").read_text(encoding="utf-8")

        _run_py("series_forge.py", ["--audit-only", "--input-dir", str(inp_rep2), "--work-dir", str(work_rep2), "--out-dir", str(out_rep2), "--base-style", str(out_ext2 / "style_config.json"), "--base-mapping", str(out_ext2 / "asset_mapping.json")])
        print("  [PASS] 9. series_forge.py --extend / --replace / --audit-only 字节零漂移通过")

        # 11. v2 新增 6 项负向拦截（空占位/未真内联/重写改单位/重写删图元/审计造假/渲染状态造假）
        def _assert_v2_neg(tag: str, mutate_fn, expect_check: str) -> None:
            case_root = root / f"v2neg_{tag}"
            ci, cw, co = case_root / "inp", case_root / "work", case_root / "out"
            shutil.copytree(inp, ci)
            shutil.copytree(work, cw)
            shutil.copytree(out, co)
            mutate_fn(ci, cw, co)
            _run_py("verify_series.py", ["--input-dir", str(ci), "--work-dir", str(cw), "--out-dir", str(co)], expect_rc=1)
            rep = _read_json(co / "verification_report.json")
            assert expect_check in rep["failed_checks"], f"{tag}: 期望拦截 {expect_check}, 实际 {rep['failed_checks']}"
            print(f"  [PASS-NEG] {tag} -> 准确拦截 {expect_check}")

        def _neg_empty_placeholder(ci: Path, cw: Path, co: Path) -> None:
            p = co / "custom_figs" / "fig_a.svg"
            txt = p.read_text(encoding="utf-8")
            import re
            txt = re.sub(r'<g id="asset_asset_probe_\d+"[^>]*>.*?</g>', '<g id="asset_asset_probe_1" data-asset-id="asset_probe" data-asset-embedded="svg"></g>', txt, count=1, flags=re.S)
            p.write_text(txt, encoding="utf-8")

        def _neg_not_embedded(ci: Path, cw: Path, co: Path) -> None:
            p = co / "custom_figs" / "fig_a.svg"
            txt = p.read_text(encoding="utf-8").replace('data-asset-embedded="svg"', 'data-asset-embedded="fallback_missing"')
            p.write_text(txt, encoding="utf-8")

        def _neg_norm_label(ci: Path, cw: Path, co: Path) -> None:
            p = co / "custom_figs" / "fig_b.svg"
            p.write_text(p.read_text(encoding="utf-8").replace("0.25 μM", "0.25 mM"), encoding="utf-8")

        def _neg_norm_shape_drop(ci: Path, cw: Path, co: Path) -> None:
            p = co / "custom_figs" / "fig_b.svg"
            import re
            txt = re.sub(r'<line\b[^>]*/>', '', p.read_text(encoding="utf-8"), count=1)
            p.write_text(txt, encoding="utf-8")

        def _neg_style_audit_lie(ci: Path, cw: Path, co: Path) -> None:
            sa = _read_json(co / "style_audit.json")
            sa["off_palette_color_count"] = 99
            _write_json(co / "style_audit.json", sa)

        def _neg_render_status_lie(ci: Path, cw: Path, co: Path) -> None:
            rs = _read_json(co / "result.json")
            rs["render_status"]["png_count"] = 777
            _write_json(co / "result.json", rs)

        _assert_v2_neg("tamper_empty_asset_placeholder", _neg_empty_placeholder, "asset_and_object_fidelity")
        _assert_v2_neg("tamper_unembedded_local_asset", _neg_not_embedded, "asset_and_object_fidelity")
        _assert_v2_neg("tamper_normalized_svg_label", _neg_norm_label, "scientific_content_and_layout")
        _assert_v2_neg("tamper_normalized_svg_shape_drop", _neg_norm_shape_drop, "scientific_content_and_layout")
        _assert_v2_neg("tamper_style_audit_count", _neg_style_audit_lie, "style_audit_consistency")
        _assert_v2_neg("tamper_result_png_count", _neg_render_status_lie, "result_contract_integrity")

        # 12. v4 正向 + 负向：无 data-node-id/data-edge-id/data-rules-sha256 的外部自由 SVG 零误杀放行，但单位篡改仍拦截
        free_svg_ok = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="820" height="460" viewBox="0 0 820 460">\n'
            '  <rect x="0" y="0" width="820" height="460" rx="6" fill="#fefefe"/>\n'
            '  <rect x="60" y="140" width="240" height="140" rx="6" fill="#eef6ff" stroke="#123456" stroke-width="2.3"/>\n'
            '  <text x="180" y="218" text-anchor="middle" font-family="Helvetica Neue" font-size="14" fill="#111111">低浓度样品 50 μM</text>\n'
            '  <rect x="490" y="140" width="260" height="140" rx="6" fill="#eef6ff" stroke="#123456" stroke-width="2.3"/>\n'
            '  <text x="620" y="218" text-anchor="middle" font-family="Helvetica Neue" font-size="14" fill="#111111">高浓度对照 2 mM (n = 8)</text>\n'
            '  <text x="395" y="196" text-anchor="middle" font-family="Helvetica Neue" font-size="10" fill="#333333">梯度稀释</text>\n'
            '</svg>\n'
        )
        free_root = root / "v4_free_svg"
        fi, fw, fo = free_root / "inp", free_root / "work", free_root / "out"
        shutil.copytree(inp, fi)
        shutil.copytree(work, fw)
        shutil.copytree(out, fo)
        (fo / "custom_figs" / "fig_a.svg").write_text(free_svg_ok, encoding="utf-8")
        # 同步重建 audit-only 使 style_audit.json 与外部自由 SVG 统计口径一致（自由 SVG 不阻断）
        _run_py("series_forge.py", ["--audit-only", "--input-dir", str(fi), "--work-dir", str(fw), "--out-dir", str(fo)])
        free_rep = _read_json(fo / "verification_report.json")
        assert free_rep["overall_passed"] is True, f"外部自由 SVG 应零误杀放行: {free_rep}"
        assert free_rep["warning_count"] > 0, "外部自由 SVG 应产生 WARNING 提醒而非静默或 FAIL"
        print(f"  [PASS] 10. 外部无属性自由 SVG 零误杀放行 (warnings={free_rep['warning_count']})")

        # 同一外部自由 SVG 篡改单位 50 μM -> 50 mM，仍必须硬拦截 FAIL
        (fo / "custom_figs" / "fig_a.svg").write_text(free_svg_ok.replace("50 μM", "50 mM"), encoding="utf-8")
        _run_py("verify_series.py", ["--input-dir", str(fi), "--work-dir", str(fw), "--out-dir", str(fo)], expect_rc=1)
        free_bad_rep = _read_json(fo / "verification_report.json")
        assert "scientific_content_and_layout" in free_bad_rep["failed_checks"], (
            f"自由 SVG 单位篡改应被拦截: {free_bad_rep}"
        )
        print("  [PASS-NEG] tamper_free_svg_unit -> 准确拦截 scientific_content_and_layout")

        # 13. v4 正向：纯位图 + 文字说明（无结构化 nodes/edges、无 SVG）优雅通过，零空占位 SVG
        for variant, fig_spec in [
            ("no_figures_field", None),
            ("raster_figures_no_nodes", [
                {"figure_id": "panel_1", "title": "机制图1", "source_file": "raw_figs/panel_1.png", "orientation": "landscape"},
                {"figure_id": "panel_2", "title": "机制图2", "source_file": "raw_figs/panel_2.png", "orientation": "portrait"},
            ]),
        ]:
            bmp_root = root / f"v4_bmp_{variant}"
            bi, bw, bo = bmp_root / "inp", bmp_root / "work", bmp_root / "out"
            (bi / "raw_figs").mkdir(parents=True)
            (bi / "refs").mkdir(parents=True)
            (bi / "raw_figs" / "panel_1.png").write_bytes(TINY_PNG_BYTES)
            (bi / "raw_figs" / "panel_2.png").write_bytes(TINY_PNG_BYTES)
            (bi / "refs" / "style_ref.png").write_bytes(TINY_PNG_BYTES)
            (bi / "task.md").write_text("# 纯位图系列图测试\n仅提供位图与文字说明，请统一风格。\n", encoding="utf-8")
            bmp_case: dict[str, Any] = {
                "case_id": f"v4-bmp-{variant}",
                "title": "纯位图系列图测试",
                "output_contract": {
                    "required_fields": ["case_id", "status", "summary", "style_config", "asset_mapping", "prompts_pack", "uncertainty"],
                    "required_files": ["style_config.json", "asset_mapping.json", "prompts_pack.json", "prompts_pack.md"],
                },
            }
            if fig_spec is not None:
                bmp_case["figures"] = fig_spec
            _write_json(bi / "case.json", bmp_case)
            _run_py("series_forge.py", ["--auto", "--input-dir", str(bi), "--work-dir", str(bw), "--out-dir", str(bo)])
            bmp_res = _read_json(bo / "result.json")
            assert bmp_res["status"] == "partial", f"{variant}: 无结构化 nodes/SVG 时应诚实保持 partial"
            assert not list((bo / "figures").glob("*.svg")), f"{variant}: 不应产出空壳占位 SVG"
            assert (bo / "style_config.json").is_file() and (bo / "asset_mapping.json").is_file()
            bmp_pack = _read_json(bo / "prompts_pack.json")
            assert bmp_pack["prompt_count"] == 2, f"{variant}: 应基于位图生成 2 条提示词骨架"
            if has_pil:
                assert (bo / "series_contact_sheet.png").is_file(), f"{variant}: 含 PIL 时应生成联系表"
            bmp_ver = _read_json(bo / "verification_report.json")
            assert bmp_ver["overall_passed"] is True, f"{variant}: verify 应通过: {bmp_ver}"
        print("  [PASS] 11. 纯位图+文字说明（无结构化 nodes/无 SVG）优雅通过且零空占位图")

    print("\nALL SELF-TESTS PASSED (11 正向链路 + 15 负向篡改拦截).")


if __name__ == "__main__":
    run_all_tests()
