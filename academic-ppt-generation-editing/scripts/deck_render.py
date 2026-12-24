#!/usr/bin/env python3
"""演示稿渲染导出、空白页检测与视觉对比图合成脚本（v2）。

双模式原则（诚实上报，绝不伪造已渲染状态）：
1. 若环境中存在 libreoffice/soffice + pdftoppm：无头导出真实 PDF 与逐页 PNG，
   用隔离 UserInstallation 规避容器权限故障；用 PIL 检测空白/纯色异常页，
   并自动合成 slides_overview.png（全册缩略总览图）与 before_after_diff.png（编辑前后修改页并排对比图）。
2. 若缺失渲染工具：诚实写入 render_status = "unavailable_fallback_svg"，
   并用纯标准库导出每页 16:9 SVG 线框预览图与风险告警。
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from deck_io import (
    atomic_write_json,
    atomic_write_text,
    detect_cjk_and_latin_fonts,
    parse_pptx,
    probe_environment,
    safe_read_json,
    utc_now_iso,
)


def inspect_rendered_png(png_path: Path) -> dict[str, Any]:
    """检测单张渲染 PNG 的分辨率、亮度分布与空白/纯色异常风险。"""
    info: dict[str, Any] = {"file": png_path.name, "size_bytes": png_path.stat().st_size}
    try:
        from PIL import Image, ImageStat

        with Image.open(png_path) as img:
            info["resolution"] = [img.width, img.height]
            gray = img.convert("L")
            stat = ImageStat.Stat(gray)
            std = float(stat.stddev[0])
            mean = float(stat.mean[0])
            info["mean_luma"] = round(mean, 2)
            info["std_luma"] = round(std, 2)
            info["blank_suspected"] = std < 1.5
            info["low_content_suspected"] = 1.5 <= std < 6.0
    except Exception:
        pass
    return info


def compose_overview_grid(
    png_paths: list[Path],
    out_path: Path,
    cols: int = 3,
    thumb_w: int = 420,
    blank_indices: set[int] | None = None,
) -> dict[str, Any] | None:
    """将多页 PNG 合成为带页码标签与异常红框标注的全册缩略总览图 slides_overview.png。"""
    if not png_paths:
        return None
    try:
        from PIL import Image, ImageDraw
    except Exception:
        return None

    blank_set = blank_indices or set()
    thumbs: list[tuple[int, Image.Image]] = []
    max_h = 0
    for idx, p in enumerate(png_paths, start=1):
        with Image.open(p) as im:
            rgb = im.convert("RGB")
            ratio = thumb_w / max(rgb.width, 1)
            th = max(1, int(round(rgb.height * ratio)))
            resized = rgb.resize((thumb_w, th), Image.Resampling.LANCZOS)
            thumbs.append((idx, resized))
            max_h = max(max_h, th)

    cols = max(1, min(cols, len(thumbs)))
    rows = (len(thumbs) + cols - 1) // cols
    pad = 20
    header_h = 34
    label_h = 26
    canvas_w = pad + cols * (thumb_w + pad)
    canvas_h = header_h + pad + rows * (max_h + label_h + pad)

    canvas = Image.new("RGB", (canvas_w, canvas_h), (241, 245, 249))
    draw = ImageDraw.Draw(canvas)
    draw.rectangle([0, 0, canvas_w, header_h], fill=(27, 54, 93))
    draw.text((pad, 10), f"Slides Overview ({len(thumbs)} pages)", fill=(255, 255, 255))

    for pos, (slide_idx, im) in enumerate(thumbs):
        r = pos // cols
        c = pos % cols
        x0 = pad + c * (thumb_w + pad)
        y0 = header_h + pad + r * (max_h + label_h + pad)
        is_blank = slide_idx in blank_set
        border_clr = (220, 38, 38) if is_blank else (148, 163, 184)
        draw.rectangle([x0 - 2, y0 - 2, x0 + thumb_w + 2, y0 + im.height + 2], outline=border_clr, width=3 if is_blank else 1)
        canvas.paste(im, (x0, y0))
        tag = f"Slide {slide_idx}" + (" [BLANK?]" if is_blank else "")
        draw.text((x0 + 2, y0 + im.height + 6), tag, fill=(185, 28, 28) if is_blank else (30, 41, 59))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, format="PNG")
    return {"file": out_path.name, "resolution": [canvas_w, canvas_h], "page_count": len(thumbs)}


def compose_before_after_diff(
    before_pngs: list[Path],
    after_pngs: list[Path],
    out_path: Path,
    changed_indices: list[int] | None = None,
    thumb_w: int = 480,
) -> dict[str, Any] | None:
    """合成编辑前后修改页并排对比图 before_after_diff.png，仅保留修改/新增/删除页。"""
    if not before_pngs and not after_pngs:
        return None
    try:
        from PIL import Image, ImageChops, ImageDraw, ImageStat
    except Exception:
        return None

    max_len = max(len(before_pngs), len(after_pngs))
    pairs: list[tuple[int, Path | None, Path | None, float]] = []

    explicit = set(changed_indices or [])
    for idx in range(1, max_len + 1):
        bp = before_pngs[idx - 1] if idx - 1 < len(before_pngs) else None
        ap = after_pngs[idx - 1] if idx - 1 < len(after_pngs) else None
        diff_pct = 0.0
        if bp is None or ap is None:
            diff_pct = 100.0
        else:
            with Image.open(bp) as bi, Image.open(ap) as ai:
                b_sm = bi.convert("RGB").resize((240, 135))
                a_sm = ai.convert("RGB").resize((240, 135))
                delta = ImageChops.difference(b_sm, a_sm)
                stat = ImageStat.Stat(delta)
                diff_pct = round(sum(stat.mean) / (3.0 * 255.0) * 100.0, 2)
        if idx in explicit or diff_pct >= 0.05:
            pairs.append((idx, bp, ap, diff_pct))

    if not pairs:
        return None

    # 限制最多 8 对避免单张图片过大
    pairs = pairs[:8]
    pad = 18
    header_h = 34
    row_label_h = 24
    thumb_h = max(1, int(round(thumb_w * 9 / 16)))
    canvas_w = pad * 3 + thumb_w * 2
    canvas_h = header_h + pad + len(pairs) * (thumb_h + row_label_h + pad)

    canvas = Image.new("RGB", (canvas_w, canvas_h), (248, 250, 252))
    draw = ImageDraw.Draw(canvas)
    draw.rectangle([0, 0, canvas_w, header_h], fill=(27, 54, 93))
    draw.text((pad, 10), f"Before / After Visual Diff ({len(pairs)} changed pages)", fill=(255, 255, 255))

    def _paste_or_placeholder(path: Path | None, x: int, y: int, label: str, border: tuple[int, int, int]) -> None:
        if path and path.exists():
            with Image.open(path) as im:
                rgb = im.convert("RGB")
                scale = min(thumb_w / max(rgb.width, 1), thumb_h / max(rgb.height, 1))
                rw = max(1, int(round(rgb.width * scale)))
                rh = max(1, int(round(rgb.height * scale)))
                res = rgb.resize((rw, rh), Image.Resampling.LANCZOS)
                draw.rectangle([x - 1, y - 1, x + thumb_w + 1, y + thumb_h + 1], fill=(255, 255, 255), outline=border, width=2)
                canvas.paste(res, (x + (thumb_w - rw) // 2, y + (thumb_h - rh) // 2))
        else:
            draw.rectangle([x, y, x + thumb_w, y + thumb_h], fill=(241, 245, 249), outline=border, width=2)
            draw.text((x + thumb_w // 2 - 40, y + thumb_h // 2 - 6), label, fill=(100, 116, 139))

    for ri, (idx, bp, ap, diff_pct) in enumerate(pairs):
        y_top = header_h + pad + ri * (thumb_h + row_label_h + pad)
        draw.text((pad, y_top), f"Page {idx}  |  BEFORE  vs  AFTER  (mean pixel diff: {diff_pct:.2f}%)", fill=(30, 41, 59))
        y_img = y_top + row_label_h
        _paste_or_placeholder(bp, pad, y_img, "NEW SLIDE", (148, 163, 184))
        _paste_or_placeholder(ap, pad * 2 + thumb_w, y_img, "DELETED", (0, 114, 178))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, format="PNG")
    return {
        "file": out_path.name,
        "resolution": [canvas_w, canvas_h],
        "changed_page_pairs": [{"page_index": i, "mean_pixel_diff_pct": d} for i, _, _, d in pairs],
    }


def _export_pdf_png(pptx_path: Path, pdf_out_dir: Path, pages_dir: Path, dpi: int = 120) -> tuple[Path, list[Path]]:
    office = shutil.which("libreoffice") or shutil.which("soffice")
    pdftoppm = shutil.which("pdftoppm")
    if not office or not pdftoppm:
        raise RuntimeError("libreoffice/soffice 或 pdftoppm 不可用")
    pdf_out_dir.mkdir(parents=True, exist_ok=True)
    pages_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = pdf_out_dir / (pptx_path.stem + ".pdf")
    if pdf_path.exists():
        pdf_path.unlink()
    for old in pages_dir.glob("slide-*.png"):
        old.unlink()

    # 隔离 LibreOffice UserInstallation，规避容器无 HOME 写权限导致的失败
    with tempfile.TemporaryDirectory(prefix="lo_profile_") as prof_dir:
        lo_uri = Path(prof_dir).resolve().as_uri()
        proc = subprocess.run(
            [office, f"-env:UserInstallation={lo_uri}", "--headless", "--convert-to", "pdf", "--outdir", str(pdf_out_dir), str(pptx_path)],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if proc.returncode != 0 or not pdf_path.exists():
            raise RuntimeError(f"LibreOffice PDF 导出失败: rc={proc.returncode}, stderr={proc.stderr[:400]}")

    prefix = pages_dir / "slide"
    p2 = subprocess.run(
        [pdftoppm, "-png", "-r", str(dpi), str(pdf_path), str(prefix)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if p2.returncode != 0:
        raise RuntimeError(f"pdftoppm PNG 转换失败: rc={p2.returncode}, stderr={p2.stderr[:400]}")

    pngs = sorted(pages_dir.glob("slide-*.png"))
    return pdf_path, pngs


def _render_via_libreoffice(
    pptx_path: Path,
    out_dir: Path,
    before_pptx: Path | None = None,
    dpi: int = 120,
) -> dict[str, Any]:
    pages_dir = out_dir / "rendered_pages"
    pdf_path, pngs = _export_pdf_png(pptx_path, out_dir, pages_dir, dpi=dpi)

    page_checks = [inspect_rendered_png(png) for png in pngs]
    blank_indices = {i for i, pc in enumerate(page_checks, start=1) if pc.get("blank_suspected")}
    low_content_indices = [i for i, pc in enumerate(page_checks, start=1) if pc.get("low_content_suspected")]

    res: dict[str, Any] = {
        "render_status": "rendered_pdf_png",
        "pdf_file": pdf_path.name,
        "png_count": len(pngs),
        "pages": page_checks,
        "blank_pages": sorted(blank_indices),
        "low_content_pages": low_content_indices,
        "dpi": dpi,
    }

    overview = compose_overview_grid(pngs, out_dir / "slides_overview.png", cols=3, blank_indices=blank_indices)
    if overview:
        res["overview_image"] = overview["file"]
        res["overview_meta"] = overview

    if before_pptx and before_pptx.exists():
        diff_indices: list[int] | None = None
        diff_json_p = out_dir / "slide_diff.json"
        if diff_json_p.exists():
            try:
                dd = safe_read_json(diff_json_p)
                diff_indices = [
                    int(s["index_after"] or s["index_before"])
                    for s in dd.get("slides", [])
                    if s.get("status") in ("modified", "added", "deleted") and (s.get("index_after") or s.get("index_before"))
                ]
            except Exception:
                diff_indices = None
        with tempfile.TemporaryDirectory(prefix="ppt_before_render_") as btmp:
            b_root = Path(btmp)
            _, b_pngs = _export_pdf_png(before_pptx, b_root, b_root / "pages", dpi=dpi)
            ba = compose_before_after_diff(b_pngs, pngs, out_dir / "before_after_diff.png", changed_indices=diff_indices)
            if ba:
                res["before_after_diff_image"] = ba["file"]
                res["before_after_diff_meta"] = ba

    return res


def _estimate_overflow(text: str, cx_emu: int, cy_emu: int, font_pt: float) -> bool:
    if cx_emu <= 0 or cy_emu <= 0 or not text.strip():
        return False
    w_pt = cx_emu / 12700.0
    h_pt = cy_emu / 12700.0
    chars_per_line = max(1, int((w_pt - 14) / max(font_pt * 0.85, 4.0)))
    total_lines = 0
    for para in text.splitlines():
        total_lines += max(1, (len(para) + chars_per_line - 1) // chars_per_line)
    needed_h = total_lines * font_pt * 1.35
    return needed_h > h_pt * 1.08


def _render_fallback_svg(parsed: dict[str, Any], out_dir: Path, label: str = "") -> dict[str, Any]:
    svg_dir = out_dir / "svg_wireframes"
    svg_dir.mkdir(parents=True, exist_ok=True)
    sw = parsed["slide_size_emu"]["cx"]
    sh = parsed["slide_size_emu"]["cy"]
    vw, vh = 960.0, 540.0
    sx = vw / max(sw, 1)
    sy = vh / max(sh, 1)

    svg_files: list[str] = []
    layout_warnings: list[dict[str, Any]] = []

    for sl in parsed["slides"]:
        parts = [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{int(vw)}" height="{int(vh)}" viewBox="0 0 {int(vw)} {int(vh)}">',
            '<rect width="100%" height="100%" fill="#FFFFFF" stroke="#CBD5E1" stroke-width="2"/>',
            '<rect x="0" y="0" width="960" height="9" fill="#1B365D"/>',
            f'<text x="14" y="24" font-family="sans-serif" font-size="11" fill="#64748B">SVG 线框降级预览（未安装 LibreOffice）{xml_escape(" | " + label if label else "")} — 页 {sl["index"]} (slide_id={sl["slide_id"]})</text>',
        ]

        for shp in sl["shapes"]:
            box = shp.get("box_emu")
            if not box:
                continue
            x, y, w, h = box["x"] * sx, box["y"] * sy, box["cx"] * sx, box["cy"] * sy
            stroke = "#94A3B8"
            fill = "#F8FAFC" if shp["placeholder_type"] in ("title", "ctrTitle") else "none"
            if box["x"] < 0 or box["y"] < 0 or box["x"] + box["cx"] > sw or box["y"] + box["cy"] > sh:
                stroke = "#DC2626"
                layout_warnings.append({"slide_index": sl["index"], "shape": shp["name"], "type": "out_of_bounds"})
            fsize = 14.0
            for p in shp["paragraphs"]:
                if p["font_sizes_pt"]:
                    fsize = max(p["font_sizes_pt"])
                    break
            if _estimate_overflow(shp["text"], box["cx"], box["cy"], fsize):
                stroke = "#D97706"
                layout_warnings.append({"slide_index": sl["index"], "shape": shp["name"], "type": "text_overflow_estimated"})
            parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" fill="{fill}" stroke="{stroke}" stroke-dasharray="4,2"/>')
            preview = (shp["text"].replace("\n", " / "))[:64]
            if preview:
                parts.append(
                    f'<text x="{x + 6:.1f}" y="{y + 18:.1f}" font-family="sans-serif" font-size="12" fill="#1E293B">{xml_escape(preview)}</text>'
                )

        for im in sl["images"]:
            box = im.get("box_emu")
            if not box:
                continue
            x, y, w, h = box["x"] * sx, box["y"] * sy, box["cx"] * sx, box["cy"] * sy
            aspect_bad = (
                im.get("pixel_aspect") is not None
                and im.get("box_aspect") is not None
                and abs(im["pixel_aspect"] - im["box_aspect"]) / max(im["pixel_aspect"], 0.01) > 0.05
            )
            stroke = "#DC2626" if aspect_bad else "#0284C7"
            if aspect_bad:
                layout_warnings.append({"slide_index": sl["index"], "image": im["name"], "type": "aspect_ratio_distortion"})
            parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" fill="#E0F2FE" stroke="{stroke}" stroke-width="2"/>')
            parts.append(f'<text x="{x + 8:.1f}" y="{y + h / 2:.1f}" font-family="sans-serif" font-size="12" fill="#0369A1">IMG: {xml_escape(im["name"] or "")} ({im.get("pixel_size")})</text>')

        for ch in sl["charts"]:
            parts.append('<rect x="530" y="100" width="385" height="295" fill="#ECFDF5" stroke="#059669" stroke-width="2"/>')
            parts.append(
                f'<text x="542" y="130" font-family="sans-serif" font-size="13" fill="#065F46">CHART: {xml_escape(ch.get("title") or ch.get("name") or "")} ({ch.get("point_count", 0)} pts)</text>'
            )

        for tbl in sl.get("tables", []):
            parts.append('<rect x="530" y="100" width="385" height="240" fill="#EFF6FF" stroke="#1D4ED8" stroke-width="2"/>')
            parts.append(f'<text x="542" y="130" font-family="sans-serif" font-size="13" fill="#1E40AF">TABLE: {xml_escape(tbl.get("name") or "")} ({len(tbl.get("rows", []))} rows)</text>')

        parts.append("</svg>")
        fname = f"slide_{sl['index']:02d}_id{sl['slide_id']}.svg"
        atomic_write_text(svg_dir / fname, "\n".join(parts) + "\n")
        svg_files.append(f"svg_wireframes/{fname}")

    return {
        "render_status": "unavailable_fallback_svg",
        "reason": "当前环境未检测到 libreoffice/soffice 或 pdftoppm，已诚实降级为纯标准库 SVG 线框预览，未生成真实 PDF/PNG。",
        "svg_files": svg_files,
        "layout_warnings": layout_warnings,
    }


def render_deck(pptx_path: Path, out_dir: Path, before_pptx: Path | None = None, dpi: int = 120) -> dict[str, Any]:
    """执行渲染（含总览图/前后对比图合成）或诚实 SVG 降级导出，输出 render_report.json。"""
    env = probe_environment()
    font_info = detect_cjk_and_latin_fonts()
    parsed = parse_pptx(pptx_path)
    out_dir.mkdir(parents=True, exist_ok=True)

    # 全量字体集合比对，修复 v1 仅比对前 40 个字体导致的误报
    used_fonts = sorted({f for s in parsed["slides"] for f in s["fonts_used"]})
    detected_lower = set(font_info.get("all_fonts_lower", []))
    font_warnings = [f for f in used_fonts if detected_lower and f.lower() not in detected_lower]

    if env["render_backend"] == "libreoffice_pdftoppm":
        try:
            res = _render_via_libreoffice(pptx_path, out_dir, before_pptx=before_pptx, dpi=dpi)
        except Exception as exc:
            res = _render_fallback_svg(parsed, out_dir, label="after")
            res["libreoffice_error"] = str(exc)
    else:
        res = _render_fallback_svg(parsed, out_dir, label="after")

    if before_pptx and before_pptx.exists() and res["render_status"] == "unavailable_fallback_svg":
        b_parsed = parse_pptx(before_pptx)
        b_dir = out_dir / "before_svg"
        b_res = _render_fallback_svg(b_parsed, b_dir, label="before")
        res["before_svg_files"] = [f"before_svg/{p}" for p in b_res["svg_files"]]

    report = {
        "deck_file": pptx_path.name,
        "slide_count": parsed["slide_count"],
        "fonts_used": used_fonts,
        "cjk_font_selected": font_info["cjk_font"],
        "cjk_font_detected": font_info["cjk_font_detected"],
        "fonts_missing_risk": font_warnings,
        "cli_tools": env["cli_tools"],
        "rendered_at": utc_now_iso(),
        **res,
    }
    atomic_write_json(out_dir / "render_report.json", report)
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description="渲染 .pptx 为 PDF/PNG 及总览/前后对比图（缺失 LibreOffice/pdftoppm 时诚实导出 SVG 线框）")
    ap.add_argument("--input", required=True, help="待渲染 .pptx 路径")
    ap.add_argument("--out-dir", required=True, help="输出目录")
    ap.add_argument("--before", default=None, help="可选：编辑前基准 .pptx（用于前后并排对比图或降级对比线框）")
    ap.add_argument("--dpi", type=int, default=120, help="PNG 渲染 DPI")
    args = ap.parse_args()

    res = render_deck(Path(args.input), Path(args.out_dir), Path(args.before) if args.before else None, dpi=args.dpi)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
