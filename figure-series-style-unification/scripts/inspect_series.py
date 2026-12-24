#!/usr/bin/env python3
"""只读探查系列图输入目录，生成 series_inventory.json 并尽早落盘诚实 partial result.json。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from series_common import (  # noqa: E402
    IMAGE_EXTENSIONS,
    STYLE_DOC_EXTENSIONS,
    VECTOR_EXTENSIONS,
    compute_input_manifest,
    detect_renderers,
    infer_orientation,
    init_result_contract,
    inspect_png_header,
    parse_svg_metrics,
    read_json,
    read_text_safe,
    utc_now_iso,
    write_json,
)


def _normalize_node(raw: Any, idx: int) -> dict[str, Any]:
    if isinstance(raw, str):
        return {
            "id": f"node_{idx + 1}",
            "label": raw,
            "sublabel": "",
            "asset_id": "",
            "role": "primary",
            "unit": "",
            "layer": 0,
        }
    if not isinstance(raw, dict):
        return {"id": f"node_{idx + 1}", "label": str(raw), "asset_id": "", "role": "primary"}
    return {
        "id": str(raw.get("id") or raw.get("node_id") or f"node_{idx + 1}"),
        "label": str(raw.get("label") or raw.get("name") or raw.get("text") or raw.get("id") or f"Node {idx + 1}"),
        "sublabel": str(raw.get("sublabel") or raw.get("subtitle") or ""),
        "asset_id": str(raw.get("asset_id") or raw.get("asset") or raw.get("object_id") or ""),
        "role": str(raw.get("role") or raw.get("color_role") or "primary"),
        "unit": str(raw.get("unit") or ""),
        "layer": raw.get("layer"),
        "x": raw.get("x"),
        "y": raw.get("y"),
    }


def _normalize_edge(raw: Any, idx: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {"id": f"edge_{idx + 1}", "from": "", "to": "", "label": ""}
    return {
        "id": str(raw.get("id") or raw.get("edge_id") or f"edge_{idx + 1}"),
        "from": str(raw.get("from") or raw.get("source") or ""),
        "to": str(raw.get("to") or raw.get("target") or ""),
        "label": str(raw.get("label") or raw.get("text") or ""),
        "style": str(raw.get("style") or "solid"),
        "role": str(raw.get("role") or "edge"),
    }


def _normalize_figure(raw: dict[str, Any], idx: int) -> dict[str, Any]:
    fig_id = str(raw.get("figure_id") or raw.get("id") or f"fig_{idx + 1:02d}")
    nodes = [_normalize_node(n, i) for i, n in enumerate(raw.get("nodes") or raw.get("objects") or [])]
    edges = [_normalize_edge(e, i) for i, e in enumerate(raw.get("edges") or raw.get("links") or raw.get("relations") or [])]
    width = raw.get("width")
    height = raw.get("height")
    orient = str(raw.get("orientation") or raw.get("layout_direction") or infer_orientation(width, height))
    if orient == "unknown":
        orient = "landscape"

    # 若显式声明 expected_node_count 则保留，否则用解析的节点数
    expected_count = raw.get("expected_node_count")
    if expected_count is None:
        expected_count = len(nodes) if nodes else None

    return {
        "figure_id": fig_id,
        "title": str(raw.get("title") or raw.get("caption") or fig_id),
        "subtitle": str(raw.get("subtitle") or ""),
        "action": str(raw.get("action") or raw.get("mode") or "unify"),
        "orientation": orient,
        "flow_direction": str(raw.get("flow_direction") or ("TB" if orient == "portrait" else "LR")),
        "width": width or (760 if orient == "portrait" else 1200),
        "height": height or (1040 if orient == "portrait" else 680),
        "expected_node_count": expected_count,
        "expected_edge_count": raw.get("expected_edge_count") if raw.get("expected_edge_count") is not None else (len(edges) if edges else None),
        "nodes": nodes,
        "edges": edges,
        "required_assets": list(raw.get("required_assets") or raw.get("assets") or []),
        "required_labels": list(raw.get("required_labels") or raw.get("preserve_labels") or []),
        "preserve_items": list(raw.get("preserve_items") or raw.get("scientific_constraints") or []),
        "source_file": raw.get("source_file") or raw.get("file") or raw.get("path"),
        "output_filename": str(raw.get("output_filename") or f"{fig_id}.svg"),
        "notes": str(raw.get("notes") or raw.get("description") or ""),
    }


def _normalize_asset(raw: Any, idx: int, input_dir: Path) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    if isinstance(raw, str):
        aid = Path(raw).stem
        path_str = raw
        entry: dict[str, Any] = {
            "asset_id": aid,
            "name": aid,
            "path": path_str,
            "icon_shape": "rounded_rect",
            "color_role": "primary",
            "required_count": None,
            "forbidden_substitutions": [],
            "description": "",
        }
    elif isinstance(raw, dict):
        aid = str(raw.get("asset_id") or raw.get("id") or raw.get("object_id") or f"asset_{idx + 1}")
        path_str = str(raw.get("path") or raw.get("file") or raw.get("source") or "")
        entry = {
            "asset_id": aid,
            "name": str(raw.get("name") or raw.get("label") or aid),
            "path": path_str,
            "icon_shape": str(raw.get("icon_shape") or raw.get("icon") or raw.get("shape") or "rounded_rect"),
            "color_role": str(raw.get("color_role") or raw.get("role") or "primary"),
            "required_count": raw.get("required_count"),
            "forbidden_substitutions": list(raw.get("forbidden_substitutions") or raw.get("do_not_replace_with") or []),
            "description": str(raw.get("description") or ""),
            "semantic_label": str(raw.get("semantic_label") or raw.get("label") or raw.get("name") or aid),
        }
    else:
        return {"asset_id": f"asset_{idx + 1}", "name": str(raw), "path": "", "exists": False}, []

    exists = False
    if entry["path"]:
        candidate = input_dir / entry["path"]
        exists = candidate.is_file()
        if not exists:
            warnings.append(f"缺失素材文件: asset_id={entry['asset_id']} path={entry['path']}")
    else:
        exists = True  # 纯矢量符号/语义对象，无外部文件依赖
    entry["exists"] = exists
    return entry, warnings


def _detect_style_diffs(existing_visuals: list[dict[str, Any]]) -> dict[str, Any]:
    svgs = [v for v in existing_visuals if v.get("format") == "svg" and "colors" in v]
    pngs = [v for v in existing_visuals if v.get("format") == "png"]

    color_sets = {v["relpath"]: set(v.get("colors", [])) for v in svgs}
    font_sets = {v["relpath"]: set(v.get("font_families", [])) for v in svgs}
    stroke_sets = {v["relpath"]: set(v.get("stroke_widths", [])) for v in svgs}
    orient_map = {v["relpath"]: v.get("orientation") for v in existing_visuals}

    all_colors = sorted(set().union(*color_sets.values())) if color_sets else []
    shared_colors = sorted(set.intersection(*color_sets.values())) if len(color_sets) >= 2 else all_colors
    all_fonts = sorted(set().union(*font_sets.values())) if font_sets else []
    shared_fonts = sorted(set.intersection(*font_sets.values())) if len(font_sets) >= 2 else all_fonts

    return {
        "svg_count": len(svgs),
        "png_count": len(pngs),
        "orientations": orient_map,
        "has_mixed_orientations": len(set(orient_map.values())) > 1 if orient_map else False,
        "has_color_divergence": len(all_colors) != len(shared_colors) if len(svgs) >= 2 else False,
        "has_font_divergence": len(all_fonts) > 1 or (len(svgs) >= 2 and len(shared_fonts) != len(all_fonts)),
        "all_svg_colors": all_colors,
        "shared_svg_colors": shared_colors,
        "all_svg_fonts": all_fonts,
        "all_svg_stroke_widths": sorted(set().union(*stroke_sets.values())) if stroke_sets else [],
    }


def inspect_input(input_dir: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    manifest = compute_input_manifest(input_dir)
    uncertainty: list[str] = []
    if manifest["symlinks"]:
        uncertainty.append(f"输入目录包含符号链接（未跟随读取）: {manifest['symlinks']}")

    case_path = input_dir / "case.json"
    case_data: dict[str, Any] = {}
    if case_path.is_file():
        case_data = read_json(case_path)
    else:
        uncertainty.append("未找到 /input/case.json，仅基于目录文件列表生成探查报告。")

    task_md_text = ""
    task_md_path = input_dir / "task.md"
    if task_md_path.is_file():
        task_md_text, task_meta = read_text_safe(task_md_path)
        if task_meta["had_replacement"]:
            uncertainty.append("task.md 含无法解码字符，已使用替换字符读取。")
    else:
        uncertainty.append("未找到 task.md。")

    existing_visuals: list[dict[str, Any]] = []
    discovered_assets: list[str] = []
    style_docs: list[str] = []

    for rel in sorted(manifest["files"].keys()):
        p = input_dir / rel
        ext = p.suffix.lower()
        if rel in ("case.json", "task.md"):
            continue
        if ext in VECTOR_EXTENSIONS:
            try:
                metrics = parse_svg_metrics(p)
                metrics["relpath"] = rel
                existing_visuals.append(metrics)
            except Exception as exc:  # noqa: BLE001
                uncertainty.append(f"解析 SVG 失败 ({rel}): {exc}")
        elif ext in IMAGE_EXTENSIONS:
            if ext == ".png":
                try:
                    info = inspect_png_header(p)
                    info["relpath"] = rel
                    existing_visuals.append(info)
                except Exception as exc:  # noqa: BLE001
                    uncertainty.append(f"解析 PNG 元数据失败 ({rel}): {exc}")
            else:
                discovered_assets.append(rel)
        elif ext in STYLE_DOC_EXTENSIONS:
            style_docs.append(rel)

    raw_figures = case_data.get("figures") or case_data.get("series") or case_data.get("panels") or []
    figures = [_normalize_figure(f, i) for i, f in enumerate(raw_figures) if isinstance(f, dict)]

    raw_assets = case_data.get("assets") or case_data.get("materials") or case_data.get("objects") or []
    assets: list[dict[str, Any]] = []
    for i, a in enumerate(raw_assets):
        norm_a, warns = _normalize_asset(a, i, input_dir)
        assets.append(norm_a)
        uncertainty.extend(warns)

    # 若 case.json 中未显式列出 figures，但存在 SVG/PNG 文件，则提示需人工补充图稿结构
    if not figures and existing_visuals:
        uncertainty.append("case.json 未提供结构化 figures 列表，仅探测到已有图稿文件；节点与连线数量需结合 task.md 人工核实。")

    # 检查节点引用的 asset_id 是否都在 assets 中声明
    known_asset_ids = {a["asset_id"] for a in assets}
    for fig in figures:
        for req_aid in fig.get("required_assets", []):
            if known_asset_ids and req_aid not in known_asset_ids:
                uncertainty.append(f"图稿 {fig['figure_id']} 声明的 required_asset 未在 assets 清单中定义: {req_aid}")
        for node in fig.get("nodes", []):
            aid = node.get("asset_id")
            if aid and known_asset_ids and aid not in known_asset_ids:
                uncertainty.append(f"图稿 {fig['figure_id']} 节点 {node['id']} 引用了未声明素材: {aid}")

    reference_style = case_data.get("style_rules") or case_data.get("reference_style") or case_data.get("style") or {}
    if not isinstance(reference_style, dict):
        reference_style = {"raw_note": str(reference_style)}

    inventory: dict[str, Any] = {
        "schema_version": "1.0",
        "generated_at": utc_now_iso(),
        "case_id": case_data.get("case_id") or case_data.get("id") or "unknown-case",
        "operation_mode": str(case_data.get("operation_mode") or case_data.get("mode") or "init"),
        "title": str(case_data.get("title") or ""),
        "task_md_present": task_md_path.is_file(),
        "task_md_chars": len(task_md_text),
        "input_manifest": manifest,
        "output_contract": case_data.get("output_contract") or {},
        "reference_style": reference_style,
        "figures": figures,
        "assets": assets,
        "discovered_image_assets": discovered_assets,
        "style_docs": style_docs,
        "existing_visuals": existing_visuals,
        "style_diffs": _detect_style_diffs(existing_visuals),
        "available_renderers": detect_renderers(),
        "uncertainty": uncertainty,
    }
    return inventory, case_data


def main() -> int:
    parser = argparse.ArgumentParser(description="只读探查系列图输入并初始化诚实 partial result.json")
    parser.add_argument("--input-dir", required=True, type=Path, help="输入目录（只读，如 /input）")
    parser.add_argument("--out", required=True, type=Path, help="输出 series_inventory.json 路径")
    parser.add_argument("--init-result", type=Path, default=None, help="可选：立即落盘诚实 partial result.json 路径")
    args = parser.parse_args()

    if not args.input_dir.is_dir():
        print(f"错误: 输入目录不存在: {args.input_dir}", file=sys.stderr)
        return 2

    inventory, case_data = inspect_input(args.input_dir)
    write_json(args.out, inventory)

    if args.init_result is not None:
        result = init_result_contract(
            case_data,
            status="partial",
            summary=f"已完成输入探查（{len(inventory['figures'])} 张结构化图稿，{len(inventory['assets'])} 项素材，{len(inventory['existing_visuals'])} 张已有图像），等待统一样式与核验。",
            uncertainty=inventory["uncertainty"],
        )
        write_json(args.init_result, result)

    print(
        f"[inspect_series] case_id={inventory['case_id']} figures={len(inventory['figures'])} "
        f"assets={len(inventory['assets'])} existing_visuals={len(inventory['existing_visuals'])} "
        f"uncertainty={len(inventory['uncertainty'])}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
