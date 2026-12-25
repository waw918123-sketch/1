#!/usr/bin/env python3
"""系列图素材复用与风格统一的一站式入口（支持 --auto / --extend / --replace / --audit-only）。"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from inspect_series import inspect_input  # noqa: E402
from prompt_builder import build_prompts_pack, render_prompts_markdown  # noqa: E402
from render_series_svg import (  # noqa: E402
    _export_png_optional,
    audit_raster_images,
    normalize_existing_svg,
    render_figure_svg,
)
from series_common import (  # noqa: E402
    detect_renderers,
    infer_contract_paths,
    init_result_contract,
    inspect_png_header,
    parse_svg_metrics,
    read_json,
    utc_now_iso,
    write_json,
    write_text,
)
from series_visuals import (  # noqa: E402
    build_style_audit,
    generate_palette_swatch,
    generate_series_contact_sheet,
    save_style_audit,
)
from style_registry import build_asset_mapping, build_style_config, validate_registry_pair  # noqa: E402
from verify_series import verify_series  # noqa: E402


def _dedupe_strs(items: list[str]) -> list[str]:
    return list(dict.fromkeys(x for x in items if x))


def _resolve_fig_svg_rel(fig: dict[str, Any], cpaths: dict[str, str]) -> str:
    svg_name = str(fig.get("output_filename") or f"{fig['figure_id']}.svg")
    if not svg_name.lower().endswith(".svg"):
        svg_name = f"{Path(svg_name).stem}.svg"
    if "/" in svg_name.replace("\\", "/"):
        return Path(svg_name.replace("\\", "/")).as_posix().lstrip("./")
    return f"{cpaths['figures_dir'].rstrip('/')}/{svg_name}"


def _build_and_save_visual_audits(
    input_dir: Path,
    out_dir: Path,
    cpaths: dict[str, str],
    inventory: dict[str, Any],
    style_cfg: dict[str, Any],
    render_manifest: dict[str, Any],
    uncertainty: list[str],
    degradations: list[str],
) -> tuple[dict[str, Any], Path | None, Path | None, Path | None]:
    renderers = detect_renderers()
    figures_dir = out_dir / cpaths["figures_dir"]
    png_by_fig = {r["figure_id"]: r for r in render_manifest.get("rendered_figures", [])}
    fig_metrics_list: list[dict[str, Any]] = []
    fig_cards: list[dict[str, Any]] = []
    audit_png_paths: list[Path] = []

    expected_figs = list(inventory.get("figures") or [])
    if expected_figs:
        for fig in expected_figs:
            fid = fig["figure_id"]
            svg_rel = _resolve_fig_svg_rel(fig, cpaths)
            svg_path = out_dir / svg_rel
            if not svg_path.is_file():
                continue
            m = parse_svg_metrics(svg_path)
            m["figure_id"] = fid
            m["rewrite_mode"] = m.get("data_rewrite_mode") or png_by_fig.get(fid, {}).get("rewrite_mode") or "synthesized"
            fig_metrics_list.append(m)

            r_info = png_by_fig.get(fid, {})
            png_file = r_info.get("png_file")
            if not png_file:
                cand_png = svg_path.with_suffix(".png")
                if cand_png.is_file():
                    png_file = cand_png.name
            png_path = (svg_path.parent / png_file) if png_file else None
            if png_path and png_path.is_file():
                audit_png_paths.append(png_path)
            emb = m.get("embedded_assets", {})
            emb_total = sum(v.get("svg", 0) + v.get("raster_data_uri", 0) for v in emb.values())
            fig_cards.append(
                {
                    "figure_id": fid,
                    "orientation": m.get("orientation"),
                    "width": m.get("width"),
                    "height": m.get("height"),
                    "node_count": m.get("node_count", 0),
                    "edge_count": m.get("edge_count", 0),
                    "embedded_asset_count": emb_total,
                    "rewrite_mode": m["rewrite_mode"],
                    "png_backend": r_info.get("png_backend") or ("existing_png" if png_path else "svg_only"),
                    "colors": m.get("colors", []),
                    "png_path": str(png_path) if (png_path and png_path.is_file()) else None,
                }
            )
    elif figures_dir.is_dir():
        for svg_path in sorted(figures_dir.glob("*.svg")):
            m = parse_svg_metrics(svg_path)
            fid = str(m.get("data_figure_id") or svg_path.stem)
            m["figure_id"] = fid
            m["rewrite_mode"] = m.get("data_rewrite_mode") or "synthesized"
            fig_metrics_list.append(m)
            cand_png = svg_path.with_suffix(".png")
            if cand_png.is_file():
                audit_png_paths.append(cand_png)
            emb = m.get("embedded_assets", {})
            emb_total = sum(v.get("svg", 0) + v.get("raster_data_uri", 0) for v in emb.values())
            fig_cards.append(
                {
                    "figure_id": fid,
                    "orientation": m.get("orientation"),
                    "width": m.get("width"),
                    "height": m.get("height"),
                    "node_count": m.get("node_count", 0),
                    "edge_count": m.get("edge_count", 0),
                    "embedded_asset_count": emb_total,
                    "rewrite_mode": m["rewrite_mode"],
                    "png_backend": "existing_png" if cand_png.is_file() else "svg_only",
                    "colors": m.get("colors", []),
                    "png_path": str(cand_png) if cand_png.is_file() else None,
                }
            )

    # 若未产生 SVG/PNG 预览，优先扫描输出目录已生成的位图（避免 --audit-only 用 /input 旧图覆盖新生图结果）
    if not audit_png_paths:
        out_rasters: list[Path] = []
        seen_rp: set[Path] = set()
        for fig in expected_figs:
            fid = fig["figure_id"]
            for cand_name in (str(fig.get("output_filename") or f"{fid}.png"), f"{fid}.png"):
                cn = cand_name.replace("\\", "/").lstrip("./")
                cand_paths = [out_dir / cn] if "/" in cn else [figures_dir / cn, out_dir / cn]
                for cp in cand_paths:
                    if cp.is_file() and cp.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
                        rp = cp.resolve()
                        if rp not in seen_rp:
                            seen_rp.add(rp)
                            out_rasters.append(cp)
                        break
        if figures_dir.is_dir():
            skip_names = {Path(cpaths["palette_swatch"]).name, Path(cpaths["contact_sheet"]).name}
            same_as_out = figures_dir.resolve() == out_dir.resolve()
            for fp in sorted(figures_dir.iterdir()):
                if same_as_out and fp.name in skip_names:
                    continue
                if fp.is_file() and fp.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") and fp.resolve() not in seen_rp:
                    seen_rp.add(fp.resolve())
                    out_rasters.append(fp)
        for rp in out_rasters:
            audit_png_paths.append(rp)
            if not any(c.get("figure_id") == rp.stem for c in fig_cards):
                rw, rh, rori = 0, 0, "unknown"
                if rp.suffix.lower() == ".png":
                    try:
                        hdr = inspect_png_header(rp)
                        rw, rh, rori = int(hdr.get("width") or 0), int(hdr.get("height") or 0), str(hdr.get("orientation") or "unknown")
                    except Exception:
                        pass
                fig_cards.append({"figure_id": rp.stem, "orientation": rori, "width": rw, "height": rh, "node_count": 0, "edge_count": 0, "embedded_asset_count": 0, "rewrite_mode": "generated_raster", "png_backend": "generated_raster", "colors": [], "png_path": str(rp)})

    # 仅当输出目录完全无图时，才回退读取输入目录已有位图
    input_rasters: list[str] = list(inventory.get("existing_rasters") or [])
    for fig in expected_figs:
        sf = str(fig.get("source_file") or "").strip()
        if sf and Path(sf).suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") and sf not in input_rasters:
            input_rasters.append(sf)
    if not audit_png_paths and input_rasters:
        for rrel in input_rasters:
            rp = input_dir / rrel
            if rp.is_file():
                audit_png_paths.append(rp)
        if not fig_cards:
            for rrel in input_rasters:
                rp = input_dir / rrel
                if rp.is_file():
                    rw, rh, rori = 0, 0, "unknown"
                    if rp.suffix.lower() == ".png":
                        try:
                            hdr = inspect_png_header(rp)
                            rw, rh, rori = int(hdr.get("width") or 0), int(hdr.get("height") or 0), str(hdr.get("orientation") or "unknown")
                        except Exception:
                            pass
                    fig_cards.append({"figure_id": rp.stem, "orientation": rori, "width": rw, "height": rh, "node_count": 0, "edge_count": 0, "embedded_asset_count": 0, "rewrite_mode": "input_raster_only", "png_backend": "input_raster", "colors": [], "png_path": str(rp)})

    raster_audit: dict[str, Any] | None = None
    raster_audit_path: Path | None = None
    if audit_png_paths:
        raster_audit = audit_raster_images(audit_png_paths)
        raster_audit_path = out_dir / cpaths["raster_audit"]
        write_json(raster_audit_path, raster_audit)

    swatch_path: Path | None = None
    contact_path: Path | None = None
    if renderers.get("python_pil"):
        sp = out_dir / cpaths["palette_swatch"]
        if generate_palette_swatch(style_cfg, sp):
            swatch_path = sp
        if fig_cards:
            cp = out_dir / cpaths["contact_sheet"]
            if generate_series_contact_sheet(fig_cards, style_cfg, cp):
                contact_path = cp
    else:
        degradations.append("当前环境未安装 Pillow，已跳过 palette_swatch.png 与 series_contact_sheet.png 合成。")

    audit_manifest = dict(render_manifest)
    audit_manifest["degradations"] = _dedupe_strs(list(render_manifest.get("degradations", [])) + degradations)
    style_audit, style_audit_md = build_style_audit(
        case_id=inventory.get("case_id", style_cfg.get("case_id", "unknown-case")),
        style_cfg=style_cfg,
        figure_metrics=fig_metrics_list,
        render_manifest=audit_manifest,
        raster_audit=raster_audit,
        uncertainty=uncertainty,
        extra_render_status={
            "palette_swatch_generated": swatch_path is not None,
            "contact_sheet_generated": contact_path is not None,
        },
    )
    audit_json_path = out_dir / cpaths["style_audit_json"]
    audit_md_path = out_dir / cpaths["style_audit_md"]
    save_style_audit(style_audit, style_audit_md, audit_json_path, audit_md_path)
    return style_audit, raster_audit_path, swatch_path, contact_path


def run_forge(args: argparse.Namespace) -> int:
    input_dir: Path = args.input_dir
    out_dir: Path = args.out_dir
    work_dir: Path = args.work_dir or (out_dir.parent / "work")
    if not input_dir.is_dir():
        print(f"[series_forge] ERROR: 输入目录不存在: {input_dir}", file=sys.stderr)
        return 2

    if args.extend and args.replace:
        print("[series_forge] ERROR: --extend 与 --replace 不能同时指定", file=sys.stderr)
        return 2

    mode = "audit" if args.audit_only else ("extend" if args.extend else ("replace" if args.replace else "init"))
    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    inline_assets = not args.no_inline_assets

    # 1. 只读探查 /input 并立即落盘诚实 partial result.json（audit-only 不覆盖既有 result.json）
    inventory_path = work_dir / "series_inventory.json"
    if mode == "audit" and inventory_path.is_file():
        inventory = read_json(inventory_path)
        case_rel = inventory.get("case_rel")
        case_data = read_json(input_dir / case_rel) if (case_rel and (input_dir / case_rel).is_file()) else {}
    else:
        inventory, case_data = inspect_input(input_dir)
        write_json(inventory_path, inventory)

    cpaths = infer_contract_paths(case_data or {"output_contract": inventory.get("output_contract", {})})
    result_path = out_dir / "result.json"
    style_path = out_dir / cpaths["style_config"]
    mapping_path = out_dir / cpaths["asset_mapping"]
    prompts_json_path = out_dir / cpaths["prompts_json"]
    prompts_md_path = out_dir / cpaths["prompts_md"]
    manifest_path = out_dir / cpaths["render_manifest"]
    verify_out_path = out_dir / cpaths["verification_report"]
    figures_dir = out_dir / cpaths["figures_dir"]
    figures_dir.mkdir(parents=True, exist_ok=True)

    uncertainty = list(inventory.get("uncertainty") or [])
    degradations: list[str] = []

    if mode != "audit":
        partial = init_result_contract(
            case_data or {"case_id": inventory["case_id"], "output_contract": inventory.get("output_contract", {})},
            status="partial",
            summary=f"已完成输入探查（{len(inventory['figures'])} 张图稿，{len(inventory['assets'])} 项素材），正在执行风格统一与核验。",
            uncertainty=uncertainty,
        )
        write_json(result_path, partial)

    # 2. 构建/读取 style_config.json 与 asset_mapping.json
    base_style = read_json(args.base_style) if args.base_style else None
    base_mapping = read_json(args.base_mapping) if args.base_mapping else None
    override_style = read_json(args.override_style) if args.override_style else None
    targets = list(args.target or [])

    if mode == "audit":
        if not (style_path.is_file() and mapping_path.is_file()):
            print("[series_forge] ERROR: --audit-only 要求输出目录已存在 style_config.json 与 asset_mapping.json", file=sys.stderr)
            return 2
        style_cfg = read_json(style_path)
        asset_mapping = read_json(mapping_path)
        render_manifest = read_json(manifest_path) if manifest_path.is_file() else {"rendered_figures": [], "degradations": []}
        degradations.extend(render_manifest.get("degradations", []))
    else:
        try:
            style_cfg = build_style_config(
                inventory,
                mode=mode,
                base_style=base_style,
                override_style=override_style,
                palette_name=args.palette_name,
                input_dir=input_dir,
            )
            asset_mapping = build_asset_mapping(
                inventory,
                style_cfg,
                mode=mode,
                base_mapping=base_mapping,
                target_figures=targets or None,
            )
            reg_errs = validate_registry_pair(style_cfg, asset_mapping)
            if reg_errs:
                raise ValueError("; ".join(reg_errs))
        except ValueError as exc:
            print(f"[series_forge] ERROR: {exc}", file=sys.stderr)
            return 2

        pal_note = str(style_cfg.get("palette_extraction_note") or "").strip()
        if pal_note and not str(style_cfg.get("palette_source", "")).startswith("extracted_from_reference"):
            uncertainty.append(pal_note)
        write_json(style_path, style_cfg)
        write_json(mapping_path, asset_mapping)

        # 3. 生成结构化生图/图编辑提示词包
        prompt_targets = targets if (mode in ("extend", "replace") and targets) else None
        pack = build_prompts_pack(
            inventory,
            style_cfg,
            asset_mapping,
            anchor_figure=args.anchor,
            target_figures=prompt_targets,
        )
        write_json(prompts_json_path, pack)
        write_text(prompts_md_path, render_prompts_markdown(pack))

        # 4. 归一化重写既有 SVG / 合成矢量 SVG（默认开启真实素材内联）+ 尝试导出 PNG 预览
        renderers = detect_renderers()
        base_figs_dir = args.base_figures_dir or ((args.base_style.parent / cpaths["figures_dir"]) if args.base_style else None)
        locked_non_targets = set(asset_mapping.get("non_target_figures_locked") or []) if mode in ("extend", "replace") else set()
        rendered_records: list[dict[str, Any]] = []
        dpi = int(style_cfg["canvas_rules"].get("preferred_dpi", 300))

        for fig in inventory.get("figures", []):
            fid = fig["figure_id"]
            svg_rel = _resolve_fig_svg_rel(fig, cpaths)
            svg_path = out_dir / svg_rel
            png_path = svg_path.with_suffix(".png")
            src_rel = str(fig.get("source_file") or "").strip()
            src_path = (input_dir / src_rel) if src_rel else None

            # 纯位图或仅含文字说明（无结构化 nodes 且源图非 SVG）时不产出空占位 SVG
            if not (src_path is not None and src_path.is_file() and src_path.suffix.lower() == ".svg") and not fig.get("nodes"):
                degradations.append(f"{fid}: 无结构化 nodes 且源图非 SVG，跳过空占位 SVG 生成；请使用生图工具按 prompts_pack.md 统一输出位图。")
                continue

            svg_path.parent.mkdir(parents=True, exist_ok=True)

            # 在 extend/replace 下优先原样字节复制未受影响的非目标图稿，保证零漂移
            copied_locked = False
            if fid in locked_non_targets and (not targets or fid not in targets):
                cand_src = (base_figs_dir / svg_path.name) if (base_figs_dir and base_figs_dir.is_dir()) else None
                if cand_src is not None and cand_src.is_file():
                    if cand_src.resolve() != svg_path.resolve():
                        shutil.copy2(cand_src, svg_path)
                    cand_png = cand_src.with_suffix(".png")
                    if cand_png.is_file() and cand_png.resolve() != png_path.resolve():
                        shutil.copy2(cand_png, png_path)
                    copied_locked = True

            if copied_locked:
                m_locked = parse_svg_metrics(svg_path)
                rendered_records.append(
                    {
                        "figure_id": fid,
                        "svg_file": svg_path.name,
                        "rewrite_mode": m_locked.get("data_rewrite_mode") or "locked_copied",
                        "source_file": m_locked.get("data_source_svg") or (src_rel or None),
                        "size_bytes": svg_path.stat().st_size,
                        "png_file": png_path.name if png_path.is_file() else None,
                        "png_backend": "locked_copied" if png_path.is_file() else None,
                    }
                )
                continue

            asset_warns: list[str] = []
            rewrite_mode = "synthesized"
            if src_path is not None and src_path.is_file() and src_path.suffix.lower() == ".svg":
                svg_text = normalize_existing_svg(
                    src_path,
                    src_rel,
                    fig,
                    style_cfg,
                    asset_mapping,
                    input_dir=input_dir,
                    inline_assets=inline_assets,
                    warnings_out=asset_warns,
                )
                rewrite_mode = "normalized_existing_svg"
            else:
                svg_text = render_figure_svg(
                    fig,
                    style_cfg,
                    asset_mapping,
                    input_dir=input_dir,
                    use_inline_svg_assets=inline_assets,
                    warnings_out=asset_warns,
                )
            degradations.extend(f"{fid}: {w}" for w in asset_warns)
            write_text(svg_path, svg_text)

            ok_png, backend = _export_png_optional(svg_path, png_path, renderers, dpi=dpi, style_cfg=style_cfg)
            if ok_png and backend.startswith("matplotlib"):
                degradations.append(f"{fid}: PNG 预览由 matplotlib 兜底渲染 ({backend})，并非原生 SVG 栅格化器。")
            elif not ok_png:
                degradations.append(f"{fid}: 未导出 PNG 预览 ({backend})；请在支持 cairosvg/rsvg-convert/inkscape/matplotlib 的环境栅格化，或使用生图工具按 prompts_pack.md 生成位图。")
            rendered_records.append(
                {
                    "figure_id": fid,
                    "svg_file": svg_path.name,
                    "rewrite_mode": rewrite_mode,
                    "source_file": src_rel or None,
                    "size_bytes": svg_path.stat().st_size,
                    "png_file": png_path.name if ok_png else None,
                    "png_backend": backend,
                }
            )

        degradations = _dedupe_strs(degradations)
        render_manifest = {
            "schema_version": "2.0",
            "generated_at": utc_now_iso(),
            "case_id": inventory["case_id"],
            "rules_sha256": style_cfg["rules_sha256"],
            "operation_mode": mode,
            "inline_assets_enabled": inline_assets,
            "available_renderers": renderers,
            "rendered_count": len(rendered_records),
            "rendered_figures": rendered_records,
            "degradations": degradations,
        }
        write_json(manifest_path, render_manifest)

    # 5. 生成 raster_audit.json、palette_swatch.png、series_contact_sheet.png 与 style_audit.{json,md}
    uncertainty = _dedupe_strs(uncertainty)
    style_audit, raster_audit_path, swatch_path, contact_path = _build_and_save_visual_audits(
        input_dir=input_dir,
        out_dir=out_dir,
        cpaths=cpaths,
        inventory=inventory,
        style_cfg=style_cfg,
        render_manifest=render_manifest,
        uncertainty=uncertainty,
        degradations=degradations,
    )
    degradations = _dedupe_strs(style_audit.get("degradations", degradations))

    # 6. 更新 candidate result.json（非 audit 模式）并执行独立核验
    if mode != "audit":
        expected_fig_list = list(inventory.get("figures", []))
        fig_rels = [
            _resolve_fig_svg_rel(f, cpaths)
            for f in expected_fig_list
            if (out_dir / _resolve_fig_svg_rel(f, cpaths)).is_file()
        ]
        gen_files: list[str] = [
            cpaths["style_config"],
            cpaths["asset_mapping"],
            cpaths["prompts_json"],
            cpaths["prompts_md"],
            cpaths["style_audit_json"],
            cpaths["style_audit_md"],
            cpaths["render_manifest"],
            cpaths["verification_report"],
            *fig_rels,
        ]
        if raster_audit_path and raster_audit_path.is_file():
            gen_files.append(raster_audit_path.relative_to(out_dir).as_posix())
        if swatch_path and swatch_path.is_file():
            gen_files.append(swatch_path.relative_to(out_dir).as_posix())
        if contact_path and contact_path.is_file():
            gen_files.append(contact_path.relative_to(out_dir).as_posix())
        for r in render_manifest.get("rendered_figures", []):
            if r.get("png_file"):
                gen_files.append(f"{cpaths['figures_dir'].rstrip('/')}/{r['png_file']}")

        candidate_status = "completed" if (fig_rels and len(fig_rels) == len(expected_fig_list)) else "partial"
        res = init_result_contract(
            case_data or {"case_id": inventory["case_id"], "output_contract": inventory.get("output_contract", {})},
            status=candidate_status,
            summary=(
                f"已完成 {len(fig_rels)} 张系列图的风格统一（mode={mode}, palette_source={style_cfg.get('palette_source')}, "
                f"png_previews={style_audit['render_status']['png_count']}）。"
                if fig_rels
                else "未检测到结构化 nodes/SVG 图稿，已完成色板、映射、提示词包与已有位图审计；请使用生图工具按提示词继续出图。"
            ),
            uncertainty=uncertainty,
        )
        res.update(
            {
                "figures": fig_rels,
                "style_config": cpaths["style_config"],
                "asset_mapping": cpaths["asset_mapping"],
                "prompts_pack": cpaths["prompts_json"],
                "style_audit": cpaths["style_audit_json"],
                "verification_report": cpaths["verification_report"],
                "rules_sha256": style_cfg["rules_sha256"],
                "palette_source": style_cfg.get("palette_source"),
                "render_status": style_audit["render_status"],
                "degradations": degradations,
                "generated_files": _dedupe_strs(gen_files),
                "sources": sorted((inventory.get("input_manifest") or {}).get("files", {}).keys()),
            }
        )
        write_json(result_path, res)

    case_json_path = (input_dir / inventory["case_rel"]) if inventory.get("case_rel") else None
    report = verify_series(
        input_dir=input_dir,
        case_json_path=case_json_path,
        inventory_path=inventory_path,
        style_path=style_path,
        mapping_path=mapping_path,
        figures_dir=figures_dir,
        result_path=result_path if result_path.is_file() else None,
        prompts_path=prompts_json_path if prompts_json_path.is_file() else None,
        base_style_path=args.base_style,
        base_mapping_path=args.base_mapping,
        raster_audit_path=raster_audit_path,
        style_audit_path=out_dir / cpaths["style_audit_json"],
        render_manifest_path=manifest_path if manifest_path.is_file() else None,
        expected_out_dir=out_dir,
        report_out_path=verify_out_path,
        allow_schematic_icons=args.no_inline_assets,
    )
    write_json(verify_out_path, report)

    if mode != "audit" and not report["overall_passed"]:
        # 核验未通过时严禁保留 completed 状态
        res = read_json(result_path)
        res["status"] = "partial"
        res["uncertainty"] = _dedupe_strs(list(res.get("uncertainty", [])) + [f"verify_series 未通过: {report['failed_checks']}"])
        write_json(result_path, res)

    status_tag = "PASS" if report["overall_passed"] else "FAIL"
    print(
        f"[series_forge] {status_tag} mode={mode} figures={style_audit['figure_count']} "
        f"png={style_audit['render_status']['png_count']} palette={style_cfg.get('palette_source')} "
        f"swatch={swatch_path is not None} contact_sheet={contact_path is not None} "
        f"failed={report['failed_checks']}"
    )
    return 0 if report["overall_passed"] else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="系列图素材与风格统一一站式执行器（v2）")
    parser.add_argument("--auto", action="store_true", help="一键执行全链路（默认模式）")
    parser.add_argument("--extend", action="store_true", help="增量新增图稿（锁规则哈希与旧图）")
    parser.add_argument("--replace", action="store_true", help="替换指定图稿（锁规则哈希与非目标图）")
    parser.add_argument("--audit-only", action="store_true", help="仅重建审计与联系表并核验，不改动图稿与配置")
    parser.add_argument("--input-dir", required=True, type=Path, help="只读输入目录（如 /input）")
    parser.add_argument("--work-dir", type=Path, default=None, help="工作目录（默认 <out-dir>/../work）")
    parser.add_argument("--out-dir", required=True, type=Path, help="输出目录（如 /app/output）")
    parser.add_argument("--base-style", type=Path, default=None, help="--extend/--replace 基准 style_config.json")
    parser.add_argument("--base-mapping", type=Path, default=None, help="--extend/--replace 基准 asset_mapping.json")
    parser.add_argument("--base-figures-dir", type=Path, default=None, help="可选基准图稿目录（用于字节级复制锁定非目标 SVG）")
    parser.add_argument("--target", action="append", default=[], help="目标 figure_id（可重复传入）")
    parser.add_argument("--anchor", default=None, help="指定视觉锚点 figure_id")
    parser.add_argument("--override-style", type=Path, default=None, help="可选样式覆盖 JSON")
    parser.add_argument("--palette-name", default="okabe_ito_scientific", help="默认色板名称")
    parser.add_argument("--no-inline-assets", action="store_true", help="关闭真实素材内联（仅调试用）")
    args = parser.parse_args()
    return run_forge(args)


if __name__ == "__main__":
    raise SystemExit(main())
