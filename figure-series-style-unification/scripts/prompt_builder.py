#!/usr/bin/env python3
"""根据 style_config.json、asset_mapping.json 与图稿结构，确定性生成结构化生图/图编辑提示词包。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from series_common import read_json, utc_now_iso, write_json, write_text  # noqa: E402


def _build_global_style_block(style_cfg: dict[str, Any]) -> str:
    pal = style_cfg["palette"]
    typo = style_cfg["typography"]
    strokes = style_cfg["strokes"]
    radius = style_cfg["corner_radius"]
    arrow = style_cfg["arrow"]
    canvas = style_cfg["canvas_rules"]
    pal_str = ", ".join(f"{role}={hex_c}" for role, hex_c in pal.items())
    return (
        f"Global locked style (rules_sha256={style_cfg['rules_sha256'][:12]}): "
        f"flat vector-clean scientific illustration style ({style_cfg.get('icon_style', 'flat_outline_rounded')}); "
        f"palette [{pal_str}]; "
        f"typography Latin={typo.get('font_family_latin')}, CJK={typo.get('font_family_cjk')}, "
        f"min_font_size={typo.get('min_font_size')}px; "
        f"stroke ladder frame={strokes.get('frame')}px / node={strokes.get('node')}px / "
        f"edge={strokes.get('edge')}px / icon={strokes.get('icon')}px; "
        f"corner radius panel={radius.get('panel')}px / node={radius.get('node')}px; "
        f"arrow={arrow.get('style')} size={arrow.get('size')}px; "
        f"grid_unit={canvas.get('grid_unit')}px, margin={canvas.get('margin')}px."
    )


def _build_negative_constraints(style_cfg: dict[str, Any], fig: dict[str, Any], asset_map: dict[str, Any]) -> list[str]:
    forbidden_cm = ", ".join(style_cfg.get("forbidden_colormaps", []))
    forbidden_fx = ", ".join(style_cfg.get("forbidden_effects", []))
    n_nodes, n_edges = len(fig.get("nodes", [])), len(fig.get("edges", []))
    neg = [
        f"Do NOT change node count (must be exactly {n_nodes})." if n_nodes > 0 else "Preserve the exact object/node count shown in source_file and task.md.",
        f"Do NOT change edge/arrow relationship count (must be exactly {n_edges})." if n_edges > 0 else "Preserve the exact edge/arrow relationship structure shown in source_file and task.md.",
        f"Do NOT alter canvas orientation ({fig.get('orientation', 'landscape')}) or flow direction ({fig.get('flow_direction', 'LR')}).",
        "Do NOT alter, translate, abbreviate, or invent any scientific label, numeric value, or physical unit.",
        "Do NOT introduce unregistered colors or gradients outside the locked palette.",
        f"Forbidden colormaps: {forbidden_cm}." if forbidden_cm else "No rainbow colormaps.",
        f"Forbidden effects: {forbidden_fx}." if forbidden_fx else "No 3D bevels, heavy shadows, neon glows, or watermarks.",
        "Do NOT mix inconsistent icon line weights, font families, or corner radii across figures in the series.",
    ]
    for node in fig.get("nodes", []):
        aid = node.get("asset_id")
        if aid and aid in asset_map.get("assets", {}):
            forbids = asset_map["assets"][aid].get("forbidden_substitutions") or []
            if forbids:
                neg.append(
                    f"Do NOT replace object '{node['label']}' (asset_id={aid}) with: {', '.join(map(str, forbids))}."
                )
    return neg


def build_prompts_pack(
    inventory: dict[str, Any],
    style_cfg: dict[str, Any],
    asset_mapping: dict[str, Any],
    anchor_figure: str | None = None,
    target_figures: list[str] | None = None,
) -> dict[str, Any]:
    figures = list(inventory.get("figures") or [])
    if not figures and inventory.get("existing_rasters"):
        existing_vis = {str(v.get("relpath") or v.get("path") or ""): v for v in (inventory.get("existing_visuals") or [])}
        # 纯位图 + 文字说明案例：按输入位图真实尺寸/方向生成提示词骨架
        for idx, rrel in enumerate(inventory["existing_rasters"], start=1):
            stem = Path(rrel).stem or f"fig_{idx:02d}"
            vm = existing_vis.get(rrel) or {}
            rw, rh = int(vm.get("width") or 1200), int(vm.get("height") or 680)
            rori = str(vm.get("orientation") or ("portrait" if rh > rw else "landscape"))
            figures.append(
                {
                    "figure_id": stem,
                    "title": stem,
                    "action": "unify_existing_raster",
                    "source_file": rrel,
                    "output_filename": f"{stem}.png",
                    "orientation": rori,
                    "flow_direction": "preserve_source",
                    "width": rw,
                    "height": rh,
                    "nodes": [],
                    "edges": [],
                    "required_labels": [],
                    "notes": "纯位图输入无结构化 nodes/edges，请结合原图与 task.md 逐字核对科学标签与数量。",
                }
            )
    targets = set(target_figures or [])
    if not anchor_figure and figures:
        anchor_figure = figures[0]["figure_id"]
    elif not anchor_figure and asset_mapping.get("figure_mappings"):
        anchor_figure = sorted(asset_mapping["figure_mappings"].keys())[0]

    global_style_block = _build_global_style_block(style_cfg)
    mode = asset_mapping.get("operation_mode", "init")

    prompts: list[dict[str, Any]] = []
    for fig in figures:
        fid = fig["figure_id"]
        if targets and fid not in targets:
            continue
        is_anchor = fid == anchor_figure and mode == "init"
        fig_action = "create_anchor" if is_anchor else (mode if mode in ("extend", "replace") else fig.get("action", "unify"))

        node_lines: list[str] = []
        asset_refs: list[dict[str, Any]] = []
        for idx, node in enumerate(fig.get("nodes", []), start=1):
            aid = node.get("asset_id") or ""
            asset_info = asset_mapping.get("assets", {}).get(aid, {})
            color_role = asset_info.get("color_role") or node.get("role") or "primary"
            bound_hex = style_cfg["palette"].get(color_role, style_cfg["palette"]["primary"])
            unit_part = f" [unit: {node['unit']}]" if node.get("unit") else ""
            sub_part = f" ({node['sublabel']})" if node.get("sublabel") else ""
            asset_part = (
                f"asset={aid} (shape={asset_info.get('icon_shape', 'rounded_rect')}, "
                f"path={asset_info.get('path') or 'vector_symbol'}, color={bound_hex})"
                if aid
                else f"vector_node (color={bound_hex})"
            )
            node_lines.append(f"{idx}. id={node['id']} label=\"{node['label']}\"{sub_part}{unit_part} | {asset_part}")
            if aid:
                asset_refs.append(
                    {
                        "node_id": node["id"],
                        "asset_id": aid,
                        "path": asset_info.get("path", ""),
                        "icon_shape": asset_info.get("icon_shape", "rounded_rect"),
                        "bound_color": bound_hex,
                    }
                )
        # 即使无结构化 nodes，也要解析 fig.required_assets 写入提示词与 asset_refs
        seen_aids = {ar["asset_id"] for ar in asset_refs}
        for req_aid in (fig.get("required_assets") or []):
            req_aid_s = str(req_aid).strip()
            if not req_aid_s or req_aid_s in seen_aids:
                continue
            seen_aids.add(req_aid_s)
            ainfo = asset_mapping.get("assets", {}).get(req_aid_s, {})
            c_role = ainfo.get("color_role") or "primary"
            b_hex = style_cfg["palette"].get(c_role, style_cfg["palette"]["primary"])
            asset_refs.append({"node_id": "", "asset_id": req_aid_s, "path": ainfo.get("path", ""), "icon_shape": ainfo.get("icon_shape", "rounded_rect"), "bound_color": b_hex})
            node_lines.append(f"- required_asset={req_aid_s} (path={ainfo.get('path') or 'vector_symbol'}, shape={ainfo.get('icon_shape', 'rounded_rect')}, color={b_hex})")

        edge_lines: list[str] = []
        for idx, edge in enumerate(fig.get("edges", []), start=1):
            elabel = f" label=\"{edge['label']}\"" if edge.get("label") else ""
            edge_lines.append(f"{idx}. {edge['from']} -> {edge['to']}{elabel} (style={edge.get('style', 'solid')})")

        exact_labels = [n["label"] for n in fig.get("nodes", [])] + [
            e["label"] for e in fig.get("edges", []) if e.get("label")
        ]
        for extra_lbl in fig.get("required_labels", []):
            if extra_lbl not in exact_labels:
                exact_labels.append(extra_lbl)

        ref_clause = (
            "Establish this figure as the visual anchor for the entire series."
            if is_anchor
            else f"Match anchor figure '{anchor_figure}' visual grammar EXACTLY (same icon stroke, font family, corner radius, arrowhead, margin grid, and palette roles)."
        )

        ref_images = list(inventory.get("reference_images") or [])
        ref_img_line = (
            f"Reference style images to attach: {', '.join(ref_images)}."
            if ref_images
            else "No external reference image provided; follow locked palette and anchor figure."
        )
        extra_notes = str(fig.get("notes") or "").strip()
        n_nodes_cnt, n_edges_cnt = len(fig.get("nodes", [])), len(fig.get("edges", []))
        nodes_hdr = f"Exact nodes ({n_nodes_cnt}):\n" if n_nodes_cnt else "Required objects / assets (preserve source_file count):\n"
        edges_hdr = f"Exact directed edges ({n_edges_cnt}):\n" if n_edges_cnt else "Edges/arrows (preserve source_file structure):\n"
        labels_line = (
            f"Verbatim labels required (render identically, zero typo): {', '.join(repr(x) for x in exact_labels)}."
            if exact_labels else "Verbatim labels required: (follow source_file and task.md verbatim, zero typo)."
        )
        positive_prompt = "\n".join(
            [
                f"Task: [{fig_action}] Render scientific diagram '{fid}' — Title: \"{fig.get('title', fid)}\".",
                f"Canvas: {fig.get('width', 1200)}x{fig.get('height', 680)} px, orientation={fig.get('orientation', 'landscape')}, flow={fig.get('flow_direction', 'LR')}, white background {style_cfg['palette'].get('background', '#ffffff')}.",
                ref_clause,
                ref_img_line,
                global_style_block,
                nodes_hdr + ("\n".join(node_lines) if node_lines else "(see source_file structure verbatim)"),
                edges_hdr + ("\n".join(edge_lines) if edge_lines else "(see source_file structure verbatim)"),
                labels_line,
                *( [f"Figure notes: {extra_notes}"] if extra_notes else [] ),
                "If image-generation/editing tools are available, invoke them with anchor figure + given asset references, then visually inspect every generated PNG (objects/assets/labels/palette/orientation); redraw targeted defects up to 2 rounds.",
                "Output clean, high-contrast, publication-ready scientific diagram without decorative clutter.",
            ]
        )

        neg_constraints = _build_negative_constraints(style_cfg, fig, asset_mapping)
        prompts.append(
            {
                "figure_id": fid,
                "action": fig_action,
                "anchor_figure": anchor_figure,
                "source_file": fig.get("source_file"),
                "output_filename": fig.get("output_filename", f"{fid}.svg"),
                "orientation": fig.get("orientation", "landscape"),
                "flow_direction": fig.get("flow_direction", "LR"),
                "width": fig.get("width", 1200),
                "height": fig.get("height", 680),
                "expected_node_count": len(fig.get("nodes", [])) if fig.get("nodes") else None,
                "expected_edge_count": len(fig.get("edges", [])) if fig.get("edges") else None,
                "exact_labels": exact_labels,
                "asset_refs": asset_refs,
                "positive_prompt": positive_prompt,
                "negative_constraints": neg_constraints,
                "negative_prompt": " ".join(neg_constraints),
            }
        )

    return {
        "schema_version": "2.0",
        "generated_at": utc_now_iso(),
        "case_id": inventory.get("case_id", style_cfg.get("case_id", "unknown-case")),
        "operation_mode": mode,
        "rules_sha256": style_cfg["rules_sha256"],
        "palette_source": style_cfg.get("palette_source", "default_okabe_ito_scientific"),
        "reference_images": list(inventory.get("reference_images") or []),
        "anchor_figure": anchor_figure,
        "global_style_block": global_style_block,
        "prompt_count": len(prompts),
        "prompts": prompts,
    }


def render_prompts_markdown(pack: dict[str, Any]) -> str:
    lines = [
        f"# 系列图生图/图编辑提示词包（`{pack['case_id']}`）",
        "",
        f"- 规则哈希 (`rules_sha256`): `{pack['rules_sha256']}`",
        f"- 操作模式: `{pack['operation_mode']}`",
        f"- 视觉锚点图: `{pack['anchor_figure']}`",
        f"- 提示词数量: `{pack['prompt_count']}`",
        "",
        "## 全局锁定样式块",
        "",
        "```text",
        pack["global_style_block"],
        "```",
        "",
    ]
    for p in pack["prompts"]:
        lines.extend(
            [
                f"## 图稿 `{p['figure_id']}`（{p['action']} | {p['orientation']} | {p['width']}×{p['height']}）",
                "",
                f"- 节点数: `{p['expected_node_count'] if p['expected_node_count'] is not None else '待结合原图确认'}` / "
                f"连线数: `{p['expected_edge_count'] if p['expected_edge_count'] is not None else '待结合原图确认'}`",
                f"- 必留标签: {', '.join(f'`{lbl}`' for lbl in p['exact_labels'])}",
                "",
                "### 正向提示词",
                "",
                "```text",
                p["positive_prompt"],
                "```",
                "",
                "### 负面约束",
                "",
            ]
        )
        for neg in p["negative_constraints"]:
            lines.append(f"- {neg}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="生成结构化生图/图编辑提示词包（JSON + Markdown）")
    parser.add_argument("--inventory", required=True, type=Path, help="series_inventory.json")
    parser.add_argument("--style", required=True, type=Path, help="style_config.json")
    parser.add_argument("--mapping", required=True, type=Path, help="asset_mapping.json")
    parser.add_argument("--out-json", required=True, type=Path, help="输出 prompts_pack.json")
    parser.add_argument("--out-md", required=True, type=Path, help="输出 prompts_pack.md")
    parser.add_argument("--anchor", default=None, help="指定视觉锚点 figure_id")
    parser.add_argument("--target", action="append", default=[], help="仅生成指定图稿提示词")
    args = parser.parse_args()

    inventory = read_json(args.inventory)
    style_cfg = read_json(args.style)
    asset_mapping = read_json(args.mapping)
    pack = build_prompts_pack(
        inventory,
        style_cfg,
        asset_mapping,
        anchor_figure=args.anchor,
        target_figures=args.target or None,
    )
    write_json(args.out_json, pack)
    write_text(args.out_md, render_prompts_markdown(pack))
    print(
        f"[prompt_builder] OK count={pack['prompt_count']} rules_sha256={pack['rules_sha256'][:12]}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
