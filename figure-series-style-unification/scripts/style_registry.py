#!/usr/bin/env python3
"""构建与校验可复用样式配置 style_config.json 与素材映射 asset_mapping.json（支持 --extend / --replace 锁哈希）。"""

from __future__ import annotations

import argparse
import copy
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from series_common import (  # noqa: E402
    DEFAULT_STYLE_CORE,
    LOCKED_STYLE_KEYS,
    build_series_color_remap,
    canonical_hash,
    compute_rules_sha256,
    is_rainbow_like_name,
    normalize_color,
    read_json,
    utc_now_iso,
    validate_style_core,
    write_json,
)
from series_visuals import extract_palette_from_reference_images  # noqa: E402


def _merge_style_dict(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = _merge_style_dict(out[key], val)
        else:
            out[key] = copy.deepcopy(val)
    return out


def build_style_config(
    inventory: dict[str, Any],
    mode: str = "init",
    base_style: dict[str, Any] | None = None,
    override_style: dict[str, Any] | None = None,
    palette_name: str = "okabe_ito_scientific",
    input_dir: Path | None = None,
) -> dict[str, Any]:
    if mode in ("extend", "replace"):
        if base_style is None:
            raise ValueError(f"{mode} 模式必须提供 --base-style 以锁定已有规则哈希")
        # 严格沿用基准样式锁定的视觉规则，拒绝隐式漂移
        style_cfg = copy.deepcopy(base_style)
        expected_hash = base_style.get("rules_sha256") or compute_rules_sha256(base_style)
        recomputed = compute_rules_sha256(style_cfg)
        if expected_hash != recomputed:
            raise ValueError(f"基准样式规则哈希不一致（可能已被外部篡改）: {expected_hash} != {recomputed}")
        if override_style:
            # 若传入覆盖项试图改动锁定字段，拒绝执行
            candidate = _merge_style_dict(style_cfg, override_style)
            if compute_rules_sha256(candidate) != expected_hash:
                raise ValueError(f"{mode} 模式禁止修改已有锁定样式规则（palette/typography/strokes/corner_radius/arrow/canvas_rules/icon_style）")
        style_cfg["operation_mode"] = mode
        style_cfg["base_rules_sha256"] = expected_hash
        style_cfg["locked_hash_preserved"] = True
        style_cfg["updated_at"] = utc_now_iso()
        style_cfg["rules_sha256"] = recomputed
        style_cfg.setdefault("palette_source", base_style.get("palette_source", "default_okabe_ito_scientific"))
    else:
        if is_rainbow_like_name(palette_name):
            raise ValueError(f"禁止使用彩虹色板: {palette_name}")
        style_cfg = copy.deepcopy(DEFAULT_STYLE_CORE)
        palette_source = "default_okabe_ito_scientific"
        palette_note = ""
        palette_diagnostics: dict[str, Any] | None = None

        # 若存在参考图且提供 input_dir，自动执行 Oklab K-means++ 提色与 CVD/WCAG 优化（无 PIL 安全回退）
        ref_rels = list(inventory.get("reference_images") or [])
        if input_dir is not None and ref_rels:
            ref_paths = [input_dir / r for r in ref_rels if (input_dir / r).is_file()]
            extracted = extract_palette_from_reference_images(ref_paths, base_palette=style_cfg["palette"])
            style_cfg["palette"] = extracted["palette"]
            palette_source = str(extracted.get("source") or palette_source)
            palette_note = str(extracted.get("note") or "")
            palette_diagnostics = extracted.get("palette_diagnostics")
            if extracted.get("extracted") and palette_name == "okabe_ito_scientific":
                palette_name = "reference_extracted_scientific"

        ref = inventory.get("reference_style") or {}
        if isinstance(ref, dict):
            # 仅合并已知样式块，避免把杂项文本混入锁定核心；显式规则优先级高于参考图采样
            filtered = {k: ref[k] for k in LOCKED_STYLE_KEYS if k in ref}
            style_cfg = _merge_style_dict(style_cfg, filtered)
            if "palette" in filtered:
                palette_source = "case_explicit_style_rules"
            if "palette_name" in ref:
                palette_name = str(ref["palette_name"])
        if override_style:
            filtered_ov = {k: override_style[k] for k in LOCKED_STYLE_KEYS if k in override_style}
            style_cfg = _merge_style_dict(style_cfg, filtered_ov)
            if "palette" in filtered_ov:
                palette_source = "cli_override_style"
            if "palette_name" in override_style:
                palette_name = str(override_style["palette_name"])

        # 归一化色板 hex
        if isinstance(style_cfg.get("palette"), dict):
            norm_pal: dict[str, str] = {}
            for role, col in style_cfg["palette"].items():
                norm = normalize_color(str(col)) if col is not None else None
                norm_pal[role] = norm if norm else str(col)
            style_cfg["palette"] = norm_pal

        style_cfg.update(
            {
                "schema_version": "3.0",
                "case_id": inventory.get("case_id", "unknown-case"),
                "palette_name": palette_name,
                "palette_source": palette_source,
                "palette_extraction_note": palette_note,
                "palette_diagnostics": palette_diagnostics,
                "operation_mode": "init",
                "base_rules_sha256": None,
                "locked_hash_preserved": True,
                "created_at": utc_now_iso(),
                "updated_at": utc_now_iso(),
            }
        )
        style_cfg["rules_sha256"] = compute_rules_sha256(style_cfg)

    # 确定性跨图颜色映射表（位于 LOCKED_STYLE_KEYS 之外，不扰动 rules_sha256）
    src_colors = list((inventory.get("style_diffs") or {}).get("all_svg_colors") or [])
    if src_colors and isinstance(style_cfg.get("palette"), dict):
        merged_remap = dict(style_cfg.get("source_color_remap") or {})
        new_remap = build_series_color_remap(src_colors, style_cfg["palette"])
        for k, v in new_remap.items():
            merged_remap.setdefault(k, v)
        style_cfg["source_color_remap"] = dict(sorted(merged_remap.items()))

    style_cfg["case_id"] = inventory.get("case_id", style_cfg.get("case_id", "unknown-case"))
    errors = validate_style_core(style_cfg)
    if errors:
        raise ValueError("样式规范校验失败: " + "; ".join(errors))
    return style_cfg


def _build_figure_asset_entry(fig: dict[str, Any], palette: dict[str, str], known_assets: dict[str, dict[str, Any]]) -> dict[str, Any]:
    counts: dict[str, int] = {}
    node_bindings: list[dict[str, Any]] = []
    for node in fig.get("nodes", []):
        aid = str(node.get("asset_id") or "")
        role = str(node.get("role") or "primary")
        if aid:
            counts[aid] = counts.get(aid, 0) + 1
            if aid in known_assets:
                role = known_assets[aid].get("color_role") or role
        node_bindings.append(
            {
                "node_id": node["id"],
                "label": node.get("label", ""),
                "unit": node.get("unit", ""),
                "asset_id": aid,
                "color_role": role,
                "bound_color": palette.get(role, palette.get("primary", "#0072b2")),
            }
        )

    return {
        "figure_id": fig["figure_id"],
        "orientation": fig.get("orientation", "landscape"),
        "expected_node_count": fig.get("expected_node_count", len(fig.get("nodes", []))),
        "expected_edge_count": fig.get("expected_edge_count", len(fig.get("edges", []))),
        "required_assets": sorted(set(fig.get("required_assets", []) or list(counts.keys()))),
        "asset_counts": dict(sorted(counts.items())),
        "node_bindings": node_bindings,
        "entry_sha256": canonical_hash(
            {
                "figure_id": fig["figure_id"],
                "orientation": fig.get("orientation", "landscape"),
                "expected_node_count": fig.get("expected_node_count", len(fig.get("nodes", []))),
                "asset_counts": dict(sorted(counts.items())),
                "node_bindings": node_bindings,
            }
        ),
    }


def build_asset_mapping(
    inventory: dict[str, Any],
    style_cfg: dict[str, Any],
    mode: str = "init",
    base_mapping: dict[str, Any] | None = None,
    target_figures: list[str] | None = None,
) -> dict[str, Any]:
    palette = style_cfg["palette"]
    raw_assets = inventory.get("assets", [])

    if mode in ("extend", "replace"):
        if base_mapping is None:
            raise ValueError(f"{mode} 模式必须提供 --base-mapping")
        assets_dict: dict[str, dict[str, Any]] = copy.deepcopy(base_mapping.get("assets", {}))
        figures_map: dict[str, dict[str, Any]] = copy.deepcopy(base_mapping.get("figure_mappings", {}))
        old_figure_ids = set(figures_map.keys())
    else:
        assets_dict = {}
        figures_map = {}
        old_figure_ids = set()

    # 注册素材（extend/replace 下保留旧素材定义，仅追加新素材，禁止静默修改旧素材绑定）
    for a in raw_assets:
        aid = a["asset_id"]
        role = str(a.get("color_role") or "primary")
        bound = palette.get(role, palette.get("primary", "#0072b2"))
        record = {
            "asset_id": aid,
            "name": a.get("name", aid),
            "semantic_label": a.get("semantic_label", a.get("name", aid)),
            "path": a.get("path", ""),
            "exists": bool(a.get("exists", True)),
            "icon_shape": a.get("icon_shape", "rounded_rect"),
            "color_role": role,
            "bound_color": bound,
            "required_count": a.get("required_count"),
            "forbidden_substitutions": list(a.get("forbidden_substitutions", [])),
            "description": a.get("description", ""),
        }
        if aid in assets_dict and mode in ("extend", "replace"):
            # 检查核心字段未发生漂移
            for field in ("path", "icon_shape", "color_role", "bound_color"):
                if assets_dict[aid].get(field) != record.get(field):
                    raise ValueError(f"{mode} 模式禁止更改已有素材 {aid} 的 {field} 规则")
        else:
            assets_dict[aid] = record

    targets = set(target_figures or [])
    for fig in inventory.get("figures", []):
        fid = fig["figure_id"]
        if mode == "extend":
            if fid in old_figure_ids:
                # 严格保持旧图映射不变
                continue
            if targets and fid not in targets:
                continue
            figures_map[fid] = _build_figure_asset_entry(fig, palette, assets_dict)
        elif mode == "replace":
            if targets and fid not in targets:
                if fid in old_figure_ids:
                    continue
                raise ValueError(f"replace 模式下发现未指定目标的新图稿 {fid}，请使用 --target 或 --extend")
            if not targets and fid in old_figure_ids:
                figures_map[fid] = _build_figure_asset_entry(fig, palette, assets_dict)
            elif fid in targets:
                figures_map[fid] = _build_figure_asset_entry(fig, palette, assets_dict)
        else:
            figures_map[fid] = _build_figure_asset_entry(fig, palette, assets_dict)

    # 生成跨图复用矩阵
    reuse_matrix: dict[str, list[str]] = {aid: [] for aid in sorted(assets_dict.keys())}
    for fid in sorted(figures_map.keys()):
        used = figures_map[fid].get("asset_counts", {})
        for aid in used:
            reuse_matrix.setdefault(aid, []).append(fid)

    mapping: dict[str, Any] = {
        "schema_version": "1.0",
        "case_id": inventory.get("case_id", "unknown-case"),
        "operation_mode": mode,
        "rules_sha256": style_cfg["rules_sha256"],
        "target_figures": sorted(targets),
        "updated_at": utc_now_iso(),
        "assets": dict(sorted(assets_dict.items())),
        "figure_mappings": dict(sorted(figures_map.items())),
        "cross_figure_reuse": reuse_matrix,
        "non_target_figures_locked": sorted(old_figure_ids - targets) if mode == "replace" else sorted(old_figure_ids),
    }
    return mapping


def validate_registry_pair(style_cfg: dict[str, Any], asset_mapping: dict[str, Any]) -> list[str]:
    errors = validate_style_core(style_cfg)
    recomputed = compute_rules_sha256(style_cfg)
    if style_cfg.get("rules_sha256") != recomputed:
        errors.append(f"style_config.rules_sha256 不匹配: {style_cfg.get('rules_sha256')} != {recomputed}")
    if asset_mapping.get("rules_sha256") != recomputed:
        errors.append(f"asset_mapping.rules_sha256 与 style_config 不一致: {asset_mapping.get('rules_sha256')} != {recomputed}")

    assets = asset_mapping.get("assets") or {}
    for fid, fentry in (asset_mapping.get("figure_mappings") or {}).items():
        for req_aid in fentry.get("required_assets", []):
            if req_aid not in assets:
                errors.append(f"figure {fid} 的 required_asset 未注册: {req_aid}")
        for aid, cnt in (fentry.get("asset_counts") or {}).items():
            if aid not in assets:
                errors.append(f"figure {fid} 引用了未注册素材: {aid}")
            if cnt < 0:
                errors.append(f"figure {fid} 素材计数非法: {aid}={cnt}")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="构建与校验 style_config.json 与 asset_mapping.json")
    parser.add_argument("--inventory", type=Path, help="series_inventory.json 路径")
    parser.add_argument("--input-dir", type=Path, default=None, help="可选输入目录（用于参考图主色板提取）")
    parser.add_argument("--out-style", type=Path, help="输出 style_config.json 路径")
    parser.add_argument("--out-mapping", type=Path, help="输出 asset_mapping.json 路径")
    parser.add_argument("--override-style", type=Path, default=None, help="可选样式覆盖 JSON")
    parser.add_argument("--palette-name", default="okabe_ito_scientific", help="色板名称")
    parser.add_argument("--extend", action="store_true", help="增量新增图稿模式（锁定已有规则哈希）")
    parser.add_argument("--replace", action="store_true", help="替换目标图稿模式（锁定已有规则哈希与非目标图稿）")
    parser.add_argument("--base-style", type=Path, default=None, help="--extend/--replace 基准 style_config.json")
    parser.add_argument("--base-mapping", type=Path, default=None, help="--extend/--replace 基准 asset_mapping.json")
    parser.add_argument("--target", action="append", default=[], help="目标图稿 figure_id（可多次传入）")
    parser.add_argument("--validate", nargs=2, metavar=("STYLE_JSON", "MAPPING_JSON"), help="仅校验既有配置对")
    args = parser.parse_args()

    if args.validate:
        style_cfg = read_json(Path(args.validate[0]))
        asset_mapping = read_json(Path(args.validate[1]))
        errs = validate_registry_pair(style_cfg, asset_mapping)
        if errs:
            for e in errs:
                print(f"[style_registry] FAIL: {e}", file=sys.stderr)
            return 1
        print(f"[style_registry] PASS rules_sha256={style_cfg['rules_sha256'][:12]}")
        return 0

    if not (args.inventory and args.out_style and args.out_mapping):
        parser.error("构建模式必须指定 --inventory、--out-style 和 --out-mapping")
    if args.extend and args.replace:
        parser.error("--extend 与 --replace 不能同时指定")

    mode = "extend" if args.extend else ("replace" if args.replace else "init")
    inventory = read_json(args.inventory)
    base_style = read_json(args.base_style) if args.base_style else None
    base_mapping = read_json(args.base_mapping) if args.base_mapping else None
    override_style = read_json(args.override_style) if args.override_style else None

    try:
        style_cfg = build_style_config(
            inventory,
            mode=mode,
            base_style=base_style,
            override_style=override_style,
            palette_name=args.palette_name,
            input_dir=args.input_dir,
        )
        asset_mapping = build_asset_mapping(
            inventory,
            style_cfg,
            mode=mode,
            base_mapping=base_mapping,
            target_figures=args.target,
        )
        errs = validate_registry_pair(style_cfg, asset_mapping)
        if errs:
            raise ValueError("; ".join(errs))
    except ValueError as exc:
        print(f"[style_registry] ERROR: {exc}", file=sys.stderr)
        return 2

    write_json(args.out_style, style_cfg)
    write_json(args.out_mapping, asset_mapping)
    print(
        f"[style_registry] OK mode={mode} rules_sha256={style_cfg['rules_sha256'][:12]} "
        f"assets={len(asset_mapping['assets'])} figures={len(asset_mapping['figure_mappings'])}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
