#!/usr/bin/env python3
"""演示稿渲染导出与版式估算自检脚本。

双模式原则（诚实上报，绝不伪造已渲染状态）：
1. 若环境中存在 libreoffice/soffice + pdftoppm：无头导出真实 PDF 与逐页 PNG，
   用 fc-list 记录字体替换风险，并用 PIL 检测是否空白/异常裁切。
2. 若缺失渲染工具：诚实写入 render_status = "unavailable_fallback_svg"，
   并用纯标准库导出每页 16:9 SVG 线框预览图与总览对比图，明确标注文本框越界与图片纵横比估算风险。
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from deck_io import atomic_write_json, atomic_write_text, parse_pptx, probe_environment, utc_now_iso


def _render_via_libreoffice(pptx_path: Path, out_dir: Path, dpi: int = 120) -> dict[str, Any]:
    office = shutil.which("libreoffice") or shutil.which("soffice")
    pdftoppm = shutil.which("pdftoppm")
    if not office or not pdftoppm:
        raise RuntimeError("libreoffice/soffice 或 pdftoppm 不可用")
    out_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = out_dir / (pptx_path.stem + ".pdf")
    if pdf_path.exists():
        pdf_path.unlink()

    proc = subprocess.run(
        [office, "--headless", "--convert-to", "pdf", "--outdir", str(out_dir), str(pptx_path)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if proc.returncode != 0 or not pdf_path.exists():
        raise RuntimeError(f"LibreOffice PDF 导出失败: rc={proc.returncode}, stderr={proc.stderr[:400]}")

    pages_dir = out_dir / "rendered_pages"
    pages_dir.mkdir(parents=True, exist_ok=True)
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
    page_checks: list[dict[str, Any]] = []
    for png in pngs:
        info: dict[str, Any] = {"file": png.name, "size_bytes": png.stat().st_size}
        try:
            from PIL import Image, ImageStat

            with Image.open(png) as img:
                info["resolution"] = [img.width, img.height]
                gray = img.convert("L")
                stat = ImageStat.Stat(gray)
                info["mean_luma"] = round(stat.mean[0], 2)
                info["std_luma"] = round(stat.stddev[0], 2)
                info["blank_suspected"] = stat.stddev[0] < 1.5
        except Exception:
            pass
        page_checks.append(info)

    return {
        "render_status": "rendered_pdf_png",
        "pdf_file": pdf_path.name,
        "png_count": len(pngs),
        "pages": page_checks,
        "dpi": dpi,
    }


def _estimate_overflow(text: str, cx_emu: int, cy_emu: int, font_pt: float) -> bool:
    if cx_emu <= 0 or cy_emu <= 0 or not text.strip():
        return False
    w_pt = cx_emu / 12700.0
    h_pt = cy_emu / 12700.0
    # 估算：中文约 1.0*pt 宽，英文约 0.55*pt 宽；保守取 0.85*pt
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
            x = box["x"] * sx
            y = box["y"] * sy
            w = box["cx"] * sx
            h = box["cy"] * sy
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
            parts.append('<rect x="535" y="96" width="382" height="302" fill="#ECFDF5" stroke="#059669" stroke-width="2"/>')
            parts.append(
                f'<text x="548" y="130" font-family="sans-serif" font-size="13" fill="#065F46">CHART: {xml_escape(ch.get("title") or ch.get("name") or "")} ({ch.get("point_count", 0)} pts)</text>'
            )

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
    """执行渲染或诚实 SVG 降级导出，输出 render_report.json。"""
    env = probe_environment()
    parsed = parse_pptx(pptx_path)
    out_dir.mkdir(parents=True, exist_ok=True)

    # 字体可用性检查
    used_fonts = sorted({f for s in parsed["slides"] for f in s["fonts_used"]})
    detected = set(env.get("fonts_sample", []))
    font_warnings = [f for f in used_fonts if detected and f not in detected]

    if env["render_backend"] == "libreoffice_pdftoppm":
        try:
            res = _render_via_libreoffice(pptx_path, out_dir, dpi=dpi)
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
        "fonts_missing_risk": font_warnings,
        "cli_tools": env["cli_tools"],
        "rendered_at": utc_now_iso(),
        **res,
    }
    atomic_write_json(out_dir / "render_report.json", report)
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description="渲染 .pptx 为 PDF/PNG（缺失 LibreOffice/pdftoppm 时诚实导出 SVG 线框）")
    ap.add_argument("--input", required=True, help="待渲染 .pptx 路径")
    ap.add_argument("--out-dir", required=True, help="输出目录")
    ap.add_argument("--before", default=None, help="可选：编辑前基准 .pptx（用于降级对比线框）")
    ap.add_argument("--dpi", type=int, default=120, help="PNG 渲染 DPI")
    args = ap.parse_args()

    res = render_deck(Path(args.input), Path(args.out_dir), Path(args.before) if args.before else None, dpi=args.dpi)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
