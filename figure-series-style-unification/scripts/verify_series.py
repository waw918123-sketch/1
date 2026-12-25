#!/usr/bin/env python3
"""独立核验系列图产物一致性、输入不可变性、契约完整性与规则哈希稳定性。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from series_common import (  # noqa: E402
    compute_input_manifest,
    compute_rules_sha256,
    discover_input_layout,
    extract_output_contract_keys,
    extract_palette_from_hex_map,
    infer_contract_paths,
    inspect_png_header,
    parse_svg_metrics,
    read_json,
    read_text_safe,
    utc_now_iso,
    write_json,
)
from style_registry import validate_registry_pair  # noqa: E402


def _add_check(checks: list[dict[str, Any]], name: str, passed: bool, details: list[str], severity: str = "error") -> None:
    checks.append(
        {
            "check": name,
            "passed": bool(passed),
            "severity": severity,
            "details": details,
        }
    )


def _norm_font(s: str) -> str:
    return " ".join(s.replace("'", "").replace('"', "").lower().split())


def verify_series(
    input_dir: Path | None,
    case_json_path: Path | None,
    inventory_path: Path,
    style_path: Path,
    mapping_path: Path,
    figures_dir: Path,
    result_path: Path | None = None,
    prompts_path: Path | None = None,
    base_style_path: Path | None = None,
    base_mapping_path: Path | None = None,
    raster_audit_path: Path | None = None,
    style_audit_path: Path | None = None,
    render_manifest_path: Path | None = None,
    expected_out_dir: Path | None = None,
    report_out_path: Path | None = None,
    allow_schematic_icons: bool = False,
) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    warnings: list[str] = []

    inventory = read_json(inventory_path)
    style_cfg = read_json(style_path)
    asset_mapping = read_json(mapping_path)
    case_data = read_json(case_json_path) if (case_json_path and case_json_path.is_file()) else {}

    # 1. 输入目录 SHA-256 不可变性
    if input_dir is not None and input_dir.is_dir():
        cur_manifest = compute_input_manifest(input_dir)
        orig_manifest = inventory.get("input_manifest") or {}
        if not orig_manifest:
            _add_check(checks, "input_immutability", False, ["series_inventory.json 缺少 input_manifest 基线"])
        else:
            ok = cur_manifest.get("manifest_sha256") == orig_manifest.get("manifest_sha256")
            details = []
            if not ok:
                orig_files = orig_manifest.get("files", {})
                cur_files = cur_manifest.get("files", {})
                added = sorted(set(cur_files) - set(orig_files))
                removed = sorted(set(orig_files) - set(cur_files))
                changed = sorted(f for f in set(cur_files) & set(orig_files) if cur_files[f]["sha256"] != orig_files[f]["sha256"])
                if added:
                    details.append(f"新增文件: {added}")
                if removed:
                    details.append(f"删除文件: {removed}")
                if changed:
                    details.append(f"SHA-256 被修改: {changed}")
            _add_check(checks, "input_immutability", ok, details or ["输入目录 SHA-256 与基线完全一致"])

    # 2. 样式与素材映射配置自洽
    reg_errs = validate_registry_pair(style_cfg, asset_mapping)
    _add_check(checks, "style_registry_integrity", len(reg_errs) == 0, reg_errs or ["style_config.json 与 asset_mapping.json 校验通过"])

    # 3. 规则哈希稳定性（--extend / --replace 严禁漂移）
    cur_rules_hash = compute_rules_sha256(style_cfg)
    hash_errs: list[str] = []
    if base_style_path and base_style_path.is_file():
        base_style = read_json(base_style_path)
        base_hash = base_style.get("rules_sha256") or compute_rules_sha256(base_style)
        if cur_rules_hash != base_hash:
            hash_errs.append(f"规则哈希发生漂移: current={cur_rules_hash[:12]} != base={base_hash[:12]}")
    if style_cfg.get("operation_mode") in ("extend", "replace"):
        recorded_base = style_cfg.get("base_rules_sha256")
        if not recorded_base:
            hash_errs.append(f"{style_cfg.get('operation_mode')} 模式缺少 base_rules_sha256")
        elif recorded_base != cur_rules_hash:
            hash_errs.append(f"规则哈希与记录的 base_rules_sha256 不一致: {cur_rules_hash[:12]} != {recorded_base[:12]}")
    _add_check(checks, "style_hash_stability", len(hash_errs) == 0, hash_errs or [f"rules_sha256={cur_rules_hash[:12]} 稳定无漂移"])

    # 4. 非目标图稿映射锁定（--extend / --replace）
    if base_mapping_path and base_mapping_path.is_file():
        base_mapping = read_json(base_mapping_path)
        lock_errs: list[str] = []
        mode = asset_mapping.get("operation_mode", "init")
        targets = set(asset_mapping.get("target_figures") or [])
        base_figs = base_mapping.get("figure_mappings") or {}
        cur_figs = asset_mapping.get("figure_mappings") or {}
        for fid, b_entry in base_figs.items():
            if mode == "replace" and fid in targets:
                continue
            if fid not in cur_figs:
                lock_errs.append(f"非目标图稿映射丢失: {fid}")
            elif cur_figs[fid].get("entry_sha256") != b_entry.get("entry_sha256"):
                lock_errs.append(f"非目标图稿映射被篡改: {fid}")
        for aid, b_asset in (base_mapping.get("assets") or {}).items():
            cur_asset = (asset_mapping.get("assets") or {}).get(aid)
            if cur_asset is None:
                lock_errs.append(f"已有素材被删除: {aid}")
            else:
                for field in ("path", "icon_shape", "color_role", "bound_color"):
                    if cur_asset.get(field) != b_asset.get(field):
                        lock_errs.append(f"已有素材 {aid} 的 {field} 发生漂移")
        _add_check(checks, "non_target_mapping_lock", len(lock_errs) == 0, lock_errs or ["所有非目标图稿与既有素材定义保持锁定"])

    # 5. 基线素材、节点、科学标签与方向完整性（对照 case.json / series_inventory.json）
    expected_figs = case_data.get("figures") or case_data.get("series") or inventory.get("figures") or []
    expected_assets_raw = case_data.get("assets") or case_data.get("materials") or inventory.get("assets") or []
    expected_asset_ids = set()
    for a in expected_assets_raw:
        if isinstance(a, dict):
            aid = a.get("asset_id") or a.get("id") or a.get("object_id")
            if aid:
                expected_asset_ids.add(str(aid))
        elif isinstance(a, str):
            expected_asset_ids.add(Path(a).stem)

    asset_errs: list[str] = []
    content_errs: list[str] = []
    visual_errs: list[str] = []
    approved_palette = extract_palette_from_hex_map(style_cfg.get("palette", {}))
    approved_font = _norm_font(str(style_cfg.get("typography", {}).get("font_stack", "")))
    min_fs = float(style_cfg.get("typography", {}).get("min_font_size", 9))
    approved_strokes = {round(float(v), 2) for v in (style_cfg.get("strokes") or {}).values()}
    approved_radii = {round(float(v), 2) for v in (style_cfg.get("corner_radius") or {}).values()}

    registered_assets = set((asset_mapping.get("assets") or {}).keys())
    missing_from_registry = sorted(expected_asset_ids - registered_assets)
    if missing_from_registry:
        asset_errs.append(f"asset_mapping.json 缺失输入指定的素材: {missing_from_registry}")

    # 核验每张图稿 SVG（兼容纯位图待生图项与无 data-* 属性的外部自由 SVG）
    marker_sets: dict[str, set[str]] = {}
    svg_checked = 0
    bitmap_only_ok = 0
    actual_off_palette_total = 0
    actual_png_count = 0
    registry_assets_dict = asset_mapping.get("assets") or {}
    render_manifest = read_json(render_manifest_path) if (render_manifest_path and render_manifest_path.is_file()) else None
    _, _, contract_req_files = extract_output_contract_keys(case_data or {"output_contract": inventory.get("output_contract", {})})
    contract_req_set = {Path(rf).as_posix().lstrip("./") for rf in contract_req_files}
    contract_req_names = {Path(rf).name for rf in contract_req_files}

    for fig in expected_figs:
        fid = str(fig.get("figure_id") or fig.get("id") or "")
        if not fid:
            continue
        out_name = str(fig.get("output_filename") or f"{fid}.svg")
        if not out_name.lower().endswith(".svg"):
            out_name = f"{Path(out_name).stem}.svg"
        out_posix = out_name.replace("\\", "/").lstrip("./")
        base_out_dir = result_path.parent if result_path is not None else figures_dir.parent
        svg_path = (base_out_dir / out_posix) if "/" in out_posix else (figures_dir / out_posix)
        raw_nodes = fig.get("nodes") or fig.get("objects") or []
        raw_edges = fig.get("edges") or fig.get("links") or fig.get("relations") or []
        fig_src = str(fig.get("source_file") or "").strip()
        if not svg_path.is_file() or svg_path.stat().st_size == 0:
            # 纯位图或待生图说明项（无结构化 nodes、非 SVG 源图、契约未强制要求此 SVG）优雅放行
            svg_rel_cand = out_posix if "/" in out_posix else f"{figures_dir.name}/{out_posix}"
            svg_is_required = out_name in contract_req_names or svg_rel_cand in contract_req_set
            has_same_stem_png = svg_path.with_suffix(".png").is_file()
            if (not raw_nodes) and (not fig_src.lower().endswith(".svg")) and (not svg_is_required or has_same_stem_png):
                bitmap_only_ok += 1
                warnings.append(f"{fid}: 无结构化 nodes 且未输出 SVG（按纯位图/待生图项放行，请结合提示词与视觉回读确认）。")
                continue
            content_errs.append(f"缺少或为空的图稿文件: {out_name}")
            continue
        if svg_path.with_suffix(".png").is_file():
            actual_png_count += 1
        try:
            metrics = parse_svg_metrics(svg_path)
        except Exception as exc:  # noqa: BLE001
            content_errs.append(f"SVG 解析失败 ({out_name}): {exc}")
            continue
        svg_checked += 1

        # 区分本工具链/带契约属性的受管 SVG 与外部自由 SVG（如生图工具/Agent 自行绘制）
        is_managed_svg = bool(
            metrics.get("data_rules_sha256")
            or metrics.get("data_rewrite_mode")
            or metrics.get("node_count", 0) > 0
            or metrics.get("edge_count", 0) > 0
        )

        # 方向校验（显式方向翻转始终作为硬伤拦截）
        exp_orient = fig.get("orientation") or fig.get("layout_direction")
        if exp_orient and metrics["orientation"] != exp_orient:
            content_errs.append(f"{fid}: 布局方向不一致 expected={exp_orient} actual={metrics['orientation']}")

        # 节点数与连线数校验（外部自由 SVG 无 data-node-id/data-edge-id 时降级为 WARNING）
        exp_node_count = fig.get("expected_node_count")
        if exp_node_count is None and raw_nodes:
            exp_node_count = len(raw_nodes)
        exp_edge_count = fig.get("expected_edge_count")
        if exp_edge_count is None and raw_edges:
            exp_edge_count = len(raw_edges)
        if is_managed_svg:
            if exp_node_count is not None and metrics["node_count"] != int(exp_node_count):
                content_errs.append(f"{fid}: 节点数量不匹配 expected={exp_node_count} actual={metrics['node_count']}")
            if exp_edge_count is not None and metrics["edge_count"] != int(exp_edge_count):
                content_errs.append(f"{fid}: 连线数量不匹配 expected={exp_edge_count} actual={metrics['edge_count']}")
        elif exp_node_count is not None or exp_edge_count is not None:
            warnings.append(f"{fid}: 外部自由 SVG 未含 data-node-id/data-edge-id，跳过自动图元计数阻断（请视觉确认数量）。")

        # 对比原 SVG 核验：科学文本与方向零篡改始终严格拦截；自由 SVG 图元拆分差异仅 WARNING
        src_m: dict[str, Any] | None = None
        src_svg_rel = metrics.get("data_source_svg") or (fig_src if fig_src.lower().endswith(".svg") else None)
        if src_svg_rel and input_dir is not None and (input_dir / src_svg_rel).is_file():
            try:
                src_m = parse_svg_metrics(input_dir / src_svg_rel)
                all_rewritten_text = " ".join(metrics["texts"])
                for orig_txt in src_m.get("texts", []):
                    if orig_txt and orig_txt not in all_rewritten_text:
                        content_errs.append(f"{fid}: 原 SVG 科学文本丢失或被篡改: {orig_txt!r}")
                src_shapes = src_m.get("content_shape_count", src_m.get("shape_count", 0))
                if metrics.get("content_shape_count", 0) < src_shapes:
                    if is_managed_svg:
                        content_errs.append(
                            f"{fid}: 归一化重写后原图元数量减少: actual={metrics.get('content_shape_count')} < source={src_shapes}"
                        )
                    else:
                        warnings.append(
                            f"{fid}: 外部自由 SVG 图元数 ({metrics.get('content_shape_count')}) 少于原 SVG ({src_shapes})，请视觉确认结构完整。"
                        )
                if src_m.get("orientation") in ("landscape", "portrait") and metrics["orientation"] != src_m["orientation"]:
                    content_errs.append(f"{fid}: 画布方向被翻转: source={src_m['orientation']} actual={metrics['orientation']}")
            except Exception as exc:  # noqa: BLE001
                content_errs.append(f"{fid}: 对比原 SVG ({src_svg_rel}) 失败: {exc}")

        # 科学标签与单位零篡改校验（无论是否自由 SVG，文本与单位被改写均拦截）
        all_svg_text = " ".join(metrics["texts"])
        actual_node_labels = {n["label"] for n in metrics["nodes"]}
        for n in raw_nodes:
            if not isinstance(n, dict):
                continue
            exp_lbl = str(n.get("label") or n.get("name") or "")
            if exp_lbl and ((is_managed_svg and exp_lbl not in actual_node_labels) or exp_lbl not in all_svg_text):
                content_errs.append(f"{fid}: 科学标签缺失或被篡改: {exp_lbl!r}")
            exp_unit = str(n.get("unit") or "")
            if exp_unit and exp_unit not in all_svg_text:
                content_errs.append(f"{fid}: 科学单位缺失或被篡改: {exp_unit!r}")
        for req_lbl in fig.get("required_labels") or fig.get("preserve_labels") or []:
            if str(req_lbl) not in all_svg_text:
                content_errs.append(f"{fid}: 必留文本缺失: {req_lbl!r}")

        # 指定素材使用次数校验（受管 SVG 严查数量；自由 SVG 无 data-asset-id 仅 WARNING）
        exp_counts: dict[str, int] = {}
        for n in raw_nodes:
            if isinstance(n, dict):
                aid = str(n.get("asset_id") or n.get("asset") or n.get("object_id") or "")
                if aid:
                    exp_counts[aid] = exp_counts.get(aid, 0) + 1
        actual_counts = metrics["assets_used"]
        if is_managed_svg:
            for aid, ec in exp_counts.items():
                ac = actual_counts.get(aid, 0)
                if ac != ec:
                    asset_errs.append(f"{fid}: 素材 {aid} 数量不一致 expected={ec} actual={ac}")
        elif exp_counts and not actual_counts:
            warnings.append(f"{fid}: 外部自由 SVG 未含 data-asset-id 绑定标记，跳过自动素材计数阻断。")
        allowed_assets = set(exp_counts.keys()) | {str(x) for x in (fig.get("required_assets") or []) if x}
        if not raw_nodes and src_m is not None:
            allowed_assets |= set((src_m.get("assets_used") or {}).keys())
        extra_assets = sorted(set(actual_counts) - allowed_assets)
        if extra_assets:
            asset_errs.append(f"{fid}: 出现未指定的多余素材: {extra_assets}")

        # 真实素材内联核验（禁止空占位框；受管 SVG 本地存在素材必须真嵌入）
        emb_map = metrics.get("embedded_assets") or {}
        for emb_aid, emb_counts in emb_map.items():
            if emb_counts.get("empty", 0) > 0:
                asset_errs.append(f"{fid}: 素材 {emb_aid} 为空占位框（无真实矢量图元或 data URI）")
        if not allow_schematic_icons and input_dir is not None:
            must_embed = set(exp_counts.keys()) | {str(x) for x in (fig.get("required_assets") or []) if x}
            for aid in sorted(must_embed):
                ainfo = registry_assets_dict.get(aid) or {}
                rel_ap = str(ainfo.get("path") or "").strip()
                if not rel_ap:
                    continue
                if not (input_dir / rel_ap).is_file():
                    warnings.append(f"{fid}: 绑定素材文件在输入目录不存在 ({rel_ap})，已允许诚实回退符号。")
                    continue
                bucket = emb_map.get(aid) or {}
                real_hits = bucket.get("svg", 0) + bucket.get("raster_data_uri", 0)
                if bucket.get("fallback", 0) > 0:
                    asset_errs.append(f"{fid}: 本地存在素材 {aid} ({rel_ap}) 却被错误标为 fallback")
                elif real_hits <= 0:
                    if is_managed_svg:
                        asset_errs.append(f"{fid}: 本地存在素材 {aid} ({rel_ap}) 但未在 SVG 中真实内联/嵌入")
                    else:
                        warnings.append(f"{fid}: 外部自由 SVG 未标注 data-asset-embedded ({aid}: {rel_ap})，请视觉确认素材已落实。")

        # 跨图视觉规则一致性校验（外部自由 SVG 一律降级为 WARNING，不阻断退出码 0）
        unapproved_colors = sorted(set(metrics["colors"]) - approved_palette)
        actual_off_palette_total += len(unapproved_colors)
        if not is_managed_svg:
            if metrics["data_rules_sha256"] != cur_rules_hash:
                warnings.append(f"{fid}: 外部自由 SVG 未携带锁定 rules_sha256（已降级 WARNING 放行）。")
            if unapproved_colors:
                warnings.append(f"{fid}: 外部自由 SVG 含色板外颜色（已降级 WARNING）: {unapproved_colors}")
            bad_fonts = [ff for ff in metrics["font_families"] if _norm_font(ff) != approved_font]
            if bad_fonts:
                warnings.append(f"{fid}: 外部自由 SVG 字体栈与锁定配置不同（已降级 WARNING）: {bad_fonts}")
            small_fs = [fs for fs in metrics["font_sizes"] if fs < min_fs]
            if small_fs:
                warnings.append(f"{fid}: 外部自由 SVG 存在较小字号（已降级 WARNING）: {small_fs}")
            bad_strokes = sorted(set(metrics["stroke_widths"]) - approved_strokes)
            if bad_strokes:
                warnings.append(f"{fid}: 外部自由 SVG 描边宽度超出阶梯（已降级 WARNING）: {bad_strokes}")
            bad_radii = sorted(set(metrics["corner_radii"]) - approved_radii)
            if bad_radii:
                warnings.append(f"{fid}: 外部自由 SVG 圆角超出定义（已降级 WARNING）: {bad_radii}")
            continue

        if metrics["data_rules_sha256"] != cur_rules_hash:
            visual_errs.append(
                f"{fid}: SVG rules_sha256 不一致 svg={metrics['data_rules_sha256']} != style={cur_rules_hash}"
            )
        if unapproved_colors:
            visual_errs.append(f"{fid}: 使用了未登记的色板外颜色: {unapproved_colors}")
        for ff in metrics["font_families"]:
            if _norm_font(ff) != approved_font:
                visual_errs.append(f"{fid}: 字体栈不一致 actual={ff!r}")
        for fs in metrics["font_sizes"]:
            if fs < min_fs:
                visual_errs.append(f"{fid}: 字号低于最小阈值 ({fs} < {min_fs})")
        bad_strokes = sorted(set(metrics["stroke_widths"]) - approved_strokes)
        if bad_strokes:
            visual_errs.append(f"{fid}: 描边宽度超出阶梯定义: {bad_strokes}")
        bad_radii = sorted(set(metrics["corner_radii"]) - approved_radii)
        if bad_radii:
            visual_errs.append(f"{fid}: 圆角半径超出定义: {bad_radii}")
        marker_sets[fid] = set(metrics["marker_ids"])

    if len(marker_sets) >= 2:
        first_markers = next(iter(marker_sets.values()))
        for fid, ms in marker_sets.items():
            if ms != first_markers:
                visual_errs.append(f"{fid}: 箭头 marker 定义与其他图稿不一致: {sorted(ms)} vs {sorted(first_markers)}")

    _add_check(checks, "asset_and_object_fidelity", len(asset_errs) == 0, asset_errs or ["所有指定对象/素材与数量精确匹配（自由 SVG 未标属性项见 warnings）"])
    _add_check(
        checks,
        "scientific_content_and_layout",
        len(content_errs) == 0 and (svg_checked + bitmap_only_ok) == len(expected_figs),
        content_errs or [f"{svg_checked} 张 SVG + {bitmap_only_ok} 张位图/待生图项的标签/单位/方向核验通过"],
    )
    _add_check(checks, "cross_figure_visual_consistency", len(visual_errs) == 0, visual_errs or [f"{len(marker_sets)} 张受管 SVG 规则一致（自由 SVG 差异见 warnings）"])

    # 6. 提示词包核验（可选）
    if prompts_path and prompts_path.is_file():
        p_errs: list[str] = []
        try:
            pack = read_json(prompts_path)
            if pack.get("rules_sha256") != cur_rules_hash:
                p_errs.append("prompts_pack.json 的 rules_sha256 与 style_config.json 不一致")
            if not pack.get("prompts"):
                if expected_figs:
                    p_errs.append("prompts_pack.json 不含任何图稿提示词")
                else:
                    warnings.append("无结构化 figures，prompts_pack.json 仅含全局样式规则（请结合 task.md 补充生图提示词）。")
            else:
                for p in pack["prompts"]:
                    if not p.get("negative_constraints"):
                        p_errs.append(f"提示词 {p.get('figure_id')} 缺少负面约束")
        except Exception as exc:  # noqa: BLE001
            p_errs.append(f"解析 prompts_pack.json 失败: {exc}")
        _add_check(checks, "prompts_pack_integrity", len(p_errs) == 0, p_errs or ["prompts_pack.json 规则哈希与负面约束完整"])

    # 7. 位图审计结果检查（可选）
    if raster_audit_path and raster_audit_path.is_file():
        r_errs: list[str] = []
        audit = read_json(raster_audit_path)
        for im in audit.get("images", []):
            if "error" in im:
                r_errs.append(f"位图损坏或不可读: {im.get('file')} ({im['error']})")
            elif str(im.get("file", "")).lower().endswith(".png"):
                full_p = figures_dir / im["file"]
                if full_p.is_file():
                    try:
                        inspect_png_header(full_p)
                    except Exception as exc:  # noqa: BLE001
                        r_errs.append(f"PNG 头校验失败 ({im['file']}): {exc}")
        warnings.extend(audit.get("warnings", []))
        _add_check(checks, "raster_audit_integrity", len(r_errs) == 0, r_errs or [f"位图审计通过（backend={audit.get('sampling_backend')}）"])

    # 7.5 量化风格审计 style_audit.json 一致性核验（可选）
    if style_audit_path and style_audit_path.is_file():
        sa_errs: list[str] = []
        try:
            sa = read_json(style_audit_path)
            if sa.get("rules_sha256") != cur_rules_hash:
                sa_errs.append("style_audit.json 的 rules_sha256 与 style_config.json 不一致")
            if sa.get("figure_count") != svg_checked:
                sa_errs.append(f"style_audit.figure_count={sa.get('figure_count')} 与实测 SVG 数={svg_checked} 不一致")
            if sa.get("off_palette_color_count") != actual_off_palette_total:
                sa_errs.append(
                    f"style_audit.off_palette_color_count={sa.get('off_palette_color_count')} "
                    f"与实测色板外色总数={actual_off_palette_total} 不一致"
                )
            rs = sa.get("render_status") or {}
            if rs.get("svg_count") != svg_checked:
                sa_errs.append(f"style_audit.render_status.svg_count={rs.get('svg_count')} != {svg_checked}")
            if rs.get("png_count") != actual_png_count:
                sa_errs.append(f"style_audit.render_status.png_count={rs.get('png_count')} 与实存 PNG 数={actual_png_count} 不一致")
            if actual_png_count == 0 and svg_checked > 0 and not sa.get("degradations"):
                warnings.append("无 PNG 预览输出且 style_audit.degradations 为空，建议诚实记录缺少 cairosvg 等降级说明。")
        except Exception as exc:  # noqa: BLE001
            sa_errs.append(f"解析 style_audit.json 失败: {exc}")
        _add_check(checks, "style_audit_consistency", len(sa_errs) == 0, sa_errs or ["style_audit.json 量化统计与渲染降级记录一致"])

    # 8. result.json 契约与文件完整性校验
    if result_path is not None:
        c_errs: list[str] = []
        if not result_path.is_file():
            c_errs.append(f"缺少 result.json: {result_path.name}")
        else:
            try:
                res = read_json(result_path)
                expected_case_id = case_data.get("case_id") or case_data.get("id") or inventory.get("case_id")
                if expected_case_id and res.get("case_id") != expected_case_id:
                    c_errs.append(f"case_id 不一致 expected={expected_case_id} actual={res.get('case_id')}")
                _, req_fields, req_files = extract_output_contract_keys(case_data or {"output_contract": inventory.get("output_contract", {})})
                for fk in req_fields:
                    if fk not in res:
                        c_errs.append(f"result.json 缺失 output_contract 字段: {fk}")
                # 诚实核验 render_status 与 degradations
                res_rs = res.get("render_status")
                if isinstance(res_rs, dict) and "png_count" in res_rs and res_rs["png_count"] != actual_png_count:
                    c_errs.append(f"result.json render_status.png_count={res_rs['png_count']} 与实存 PNG 数={actual_png_count} 不一致")
                if render_manifest and render_manifest.get("degradations") and "degradations" in res and not res.get("degradations"):
                    warnings.append("render_manifest 记录了降级项（如无 cairosvg），建议同步写入 result.json.degradations。")
                base_out = expected_out_dir or result_path.parent
                resolved_out = report_out_path.resolve() if report_out_path is not None else None
                for rf in req_files:
                    rf_path = base_out / rf
                    if resolved_out is not None and rf_path.resolve() == resolved_out:
                        continue  # 本次运行的核验报告将在校验结束后立即落盘
                    if not rf_path.is_file() or rf_path.stat().st_size == 0:
                        c_errs.append(f"output_contract 必填文件缺失或为空: {rf}")
                    elif rf_path.suffix.lower() in (".json", ".md", ".txt", ".svg"):
                        _, emeta = read_text_safe(rf_path)
                        if emeta["had_replacement"]:
                            c_errs.append(f"必填文本文件含编码损坏字符: {rf}")
            except Exception as exc:  # noqa: BLE001
                c_errs.append(f"解析 result.json 失败: {exc}")
        _add_check(checks, "result_contract_integrity", len(c_errs) == 0, c_errs or ["result.json 的 case_id、契约字段、诚实状态及必填文件全部通过"])

    failed = [c["check"] for c in checks if not c["passed"] and c["severity"] == "error"]
    return {
        "schema_version": "1.0",
        "generated_at": utc_now_iso(),
        "case_id": case_data.get("case_id") or inventory.get("case_id", "unknown-case"),
        "rules_sha256": cur_rules_hash,
        "overall_passed": len(failed) == 0,
        "failed_checks": failed,
        "warning_count": len(warnings),
        "warnings": warnings,
        "checks": checks,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="独立核验系列图产物一致性与契约完整性（支持 --input-dir + --out-dir 自动发现）")
    parser.add_argument("--input-dir", type=Path, default=None, help="原始只读输入目录（校验 SHA-256 不可变性并自动发现 case.json）")
    parser.add_argument("--work-dir", type=Path, default=None, help="可选工作目录（自动查找 series_inventory.json）")
    parser.add_argument("--case-json", type=Path, default=None, help="case.json 路径（可选，默认自动发现）")
    parser.add_argument("--inventory", type=Path, default=None, help="series_inventory.json 路径（可选，--out-dir 下自动发现）")
    parser.add_argument("--style", type=Path, default=None, help="style_config.json 路径（可选，--out-dir 下自动发现）")
    parser.add_argument("--mapping", type=Path, default=None, help="asset_mapping.json 路径（可选，--out-dir 下自动发现）")
    parser.add_argument("--figures-dir", type=Path, default=None, help="生成的 SVG/PNG 图稿目录（可选，--out-dir 下自动发现）")
    parser.add_argument("--result-json", type=Path, default=None, help="result.json 路径（可选，--out-dir 下自动发现）")
    parser.add_argument("--prompts-json", type=Path, default=None, help="prompts_pack.json 路径（可选，--out-dir 下自动发现）")
    parser.add_argument("--base-style", type=Path, default=None, help="--extend/--replace 基准 style_config.json")
    parser.add_argument("--base-mapping", type=Path, default=None, help="--extend/--replace 基准 asset_mapping.json")
    parser.add_argument("--raster-audit", type=Path, default=None, help="raster_audit.json 路径")
    parser.add_argument("--style-audit", type=Path, default=None, help="style_audit.json 路径")
    parser.add_argument("--render-manifest", type=Path, default=None, help="render_manifest.json 路径")
    parser.add_argument("--out-dir", type=Path, default=None, help="输出目录（启用自动发现并作必填文件相对根目录）")
    parser.add_argument("--out", type=Path, default=None, help="输出 verification_report.json 路径（默认 <out-dir>/verification_report.json）")
    parser.add_argument("--allow-schematic-icons", action="store_true", help="允许不内联本地素材文件而使用统一符号")
    args = parser.parse_args()

    out_dir = args.out_dir
    case_json_path = args.case_json
    case_data: dict[str, Any] = {}
    if case_json_path and case_json_path.is_file():
        case_data = read_json(case_json_path)
    elif args.input_dir and args.input_dir.is_dir():
        layout = discover_input_layout(args.input_dir)
        if layout["case_rel"]:
            case_json_path = args.input_dir / layout["case_rel"]
            case_data = layout["case_data"] or {}
    cpaths = infer_contract_paths(case_data)

    inv_path = args.inventory
    if inv_path is None and out_dir is not None:
        cands = []
        if args.work_dir is not None:
            cands.append(args.work_dir / "series_inventory.json")
        cands.extend([out_dir.parent / "work" / "series_inventory.json", out_dir / "series_inventory.json"])
        inv_path = next((p for p in cands if p.is_file()), cands[0])

    style_path = args.style or ((out_dir / cpaths["style_config"]) if out_dir else None)
    mapping_path = args.mapping or ((out_dir / cpaths["asset_mapping"]) if out_dir else None)
    figures_dir = args.figures_dir or ((out_dir / cpaths["figures_dir"]) if out_dir else None)
    result_path = args.result_json or ((out_dir / "result.json") if (out_dir and (out_dir / "result.json").is_file()) else None)
    prompts_path = args.prompts_json or ((out_dir / cpaths["prompts_json"]) if (out_dir and (out_dir / cpaths["prompts_json"]).is_file()) else None)
    raster_audit_path = args.raster_audit or ((out_dir / cpaths["raster_audit"]) if (out_dir and (out_dir / cpaths["raster_audit"]).is_file()) else None)
    style_audit_path = args.style_audit or ((out_dir / cpaths["style_audit_json"]) if (out_dir and (out_dir / cpaths["style_audit_json"]).is_file()) else None)
    render_manifest_path = args.render_manifest or ((out_dir / cpaths["render_manifest"]) if (out_dir and (out_dir / cpaths["render_manifest"]).is_file()) else None)
    report_out = args.out or ((out_dir / cpaths["verification_report"]) if out_dir else None)

    missing = [name for name, p in [("inventory", inv_path), ("style", style_path), ("mapping", mapping_path), ("figures-dir", figures_dir), ("out", report_out)] if p is None]
    if missing:
        parser.error(f"缺少必要参数（或传 --out-dir 开启自动发现）: {', '.join(missing)}")
    if not inv_path.is_file():  # type: ignore[union-attr]
        print(f"[verify_series] ERROR: 未找到 series_inventory.json: {inv_path}", file=sys.stderr)
        return 2

    report = verify_series(
        input_dir=args.input_dir,
        case_json_path=case_json_path,
        inventory_path=inv_path,  # type: ignore[arg-type]
        style_path=style_path,  # type: ignore[arg-type]
        mapping_path=mapping_path,  # type: ignore[arg-type]
        figures_dir=figures_dir,  # type: ignore[arg-type]
        result_path=result_path,
        prompts_path=prompts_path,
        base_style_path=args.base_style,
        base_mapping_path=args.base_mapping,
        raster_audit_path=raster_audit_path,
        style_audit_path=style_audit_path,
        render_manifest_path=render_manifest_path,
        expected_out_dir=out_dir,
        report_out_path=report_out,
        allow_schematic_icons=args.allow_schematic_icons,
    )
    write_json(report_out, report)  # type: ignore[arg-type]
    status = "PASS" if report["overall_passed"] else "FAIL"
    print(
        f"[verify_series] {status} checks={len(report['checks'])} "
        f"failed={report['failed_checks']} warnings={report['warning_count']}"
    )
    return 0 if report["overall_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
