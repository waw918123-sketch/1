#!/usr/bin/env python3
"""PPTX 渲染预览与字体风险审计脚本。

优先通道：libreoffice/soffice --headless --convert-to pdf -> pdftoppm (或 fitz) 逐页 150dpi PNG，
并调用 fc-list 检测缺失字体与替换风险。
降级通道：无 LibreOffice 时诚实标记 render_status="unavailable_fallback_svg"，
直接从最终 .pptx XML 反解析真实坐标/字号/配色/文字，导出 SVG 线框版面预览（绝不冒充真实渲染图！）。
"""

from __future__ import annotations

import argparse
import math
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from ppt_common import detect_tools, utc_now_iso, write_json

EMU_PER_PT = 12700.0
NS = {
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}


def collect_pptx_fonts(pptx_path: Path) -> list[str]:
    """扫描 .pptx 主题与幻灯片 XML 中显式引用的全部字体族名。"""
    fonts: set[str] = set()
    try:
        with zipfile.ZipFile(pptx_path, "r") as zf:
            for name in zf.namelist():
                if not name.endswith(".xml"):
                    continue
                if not (name.startswith("ppt/slides/slide") or name.startswith("ppt/theme/theme")):
                    continue
                try:
                    root = ET.fromstring(zf.read(name))
                except ET.ParseError:
                    continue
                for tag in ("latin", "ea", "cs"):
                    for el in root.findall(f".//a:{tag}", NS):
                        tf = (el.attrib.get("typeface") or "").strip()
                        if tf and not tf.startswith("+"):
                            fonts.add(tf)
    except Exception:
        pass
    return sorted(fonts)


def audit_fonts(used_fonts: list[str], tools: dict[str, Any]) -> dict[str, Any]:
    fc_list = tools["cli_commands"].get("fc-list")
    if not fc_list:
        return {
            "font_check_status": "unavailable_fc_list_missing",
            "used_fonts": used_fonts,
            "missing_fonts": [],
            "note": "当前环境缺少 fc-list，无法核实目标机器是否已安装所引字体。",
        }
    try:
        proc = subprocess.run([fc_list, ":", "family"], capture_output=True, text=True, timeout=20)
        installed_raw = proc.stdout if proc.returncode == 0 else ""
        installed: set[str] = set()
        for ln in installed_raw.splitlines():
            for fam in ln.split(","):
                f = fam.strip().lower()
                if f:
                    installed.add(f)
        missing = [f for f in used_fonts if f.lower() not in installed]
        return {
            "font_check_status": "checked",
            "used_fonts": used_fonts,
            "missing_fonts": missing,
            "note": (
                "全部引用字体在当前环境可用。" if not missing
                else f"以下字体未在本机安装，导出 PDF/换机打开时可能发生替换与行高漂移: {missing}"
            ),
        }
    except Exception as exc:
        return {
            "font_check_status": "error",
            "used_fonts": used_fonts,
            "missing_fonts": [],
            "note": f"fc-list 调用失败: {exc}",
        }


def _export_wireframe_svgs(pptx_path: Path, preview_dir: Path) -> list[str]:
    """直接从 .pptx XML 反解析各元素坐标与内容，生成诚实标注为线框降级的 SVG。"""
    svg_paths: list[str] = []
    with zipfile.ZipFile(pptx_path, "r") as zf:
        pres = ET.fromstring(zf.read("ppt/presentation.xml"))
        sz = pres.find("p:sldSz", NS)
        W = (int(sz.attrib.get("cx", "12192000")) / EMU_PER_PT) if sz is not None else 960.0
        H = (int(sz.attrib.get("cy", "6858000")) / EMU_PER_PT) if sz is not None else 540.0
        slide_names = sorted(
            (n for n in zf.namelist() if re.match(r"^ppt/slides/slide\d+\.xml$", n)),
            key=lambda x: int(re.search(r"slide(\d+)\.xml$", x).group(1)),
        )
        slide_svgs_data: list[tuple[int, str]] = []
        for idx, sname in enumerate(slide_names, 1):
            sroot = ET.fromstring(zf.read(sname))
            elems: list[str] = [
                f'<rect x="0" y="0" width="{W:.1f}" height="{H:.1f}" fill="#FFFFFF" stroke="#94A3B8" stroke-width="1"/>'
            ]
            sp_tree = sroot.find(".//p:spTree", NS)
            if sp_tree is not None:
                for child in sp_tree:
                    tag = child.tag.split("}")[-1]
                    if tag not in ("sp", "pic"):
                        continue
                    xfrm = child.find(".//a:xfrm", NS)
                    if xfrm is None:
                        continue
                    off = xfrm.find("a:off", NS)
                    ext = xfrm.find("a:ext", NS)
                    if off is None or ext is None:
                        continue
                    x = int(off.attrib.get("x", "0")) / EMU_PER_PT
                    y = int(off.attrib.get("y", "0")) / EMU_PER_PT
                    w = int(ext.attrib.get("cx", "0")) / EMU_PER_PT
                    h = int(ext.attrib.get("cy", "0")) / EMU_PER_PT
                    if w <= 0 or h <= 0:
                        continue
                    if tag == "pic":
                        elems.append(
                            f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" fill="#E0F2FE" stroke="#0284C7" stroke-dasharray="5,3"/>'
                            f'<text x="{x + w / 2:.1f}" y="{y + h / 2:.1f}" font-size="11" fill="#0369A1" text-anchor="middle">[EMBEDDED IMAGE]</text>'
                        )
                        continue
                    sp_pr = child.find("p:spPr", NS)
                    fill_hex = "none"
                    stroke_hex = "none"
                    if sp_pr is not None:
                        sf = sp_pr.find("a:solidFill/a:srgbClr", NS)
                        if sf is not None and sf.attrib.get("val"):
                            fill_hex = "#" + sf.attrib["val"]
                        ln_sf = sp_pr.find("a:ln/a:solidFill/a:srgbClr", NS)
                        if ln_sf is not None and ln_sf.attrib.get("val"):
                            stroke_hex = "#" + ln_sf.attrib["val"]
                    elems.append(
                        f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" fill="{fill_hex}" stroke="{stroke_hex}" stroke-width="0.8"/>'
                    )
                    tx_body = child.find("p:txBody", NS)
                    if tx_body is not None:
                        cur_y = y + 14.0
                        for p in tx_body.findall("a:p", NS):
                            runs = p.findall("a:r", NS)
                            ptxt = "".join((r.find("a:t", NS).text or "") for r in runs if r.find("a:t", NS) is not None).strip()
                            if not ptxt:
                                continue
                            fs_pt = 11.0
                            tclr = "#1F2937"
                            rpr = runs[0].find("a:rPr", NS) if runs else None
                            if rpr is not None:
                                if rpr.attrib.get("sz"):
                                    fs_pt = max(8.0, min(28.0, int(rpr.attrib["sz"]) / 100.0))
                                sc = rpr.find("a:solidFill/a:srgbClr", NS)
                                if sc is not None and sc.attrib.get("val"):
                                    tclr = "#" + sc.attrib["val"]
                            max_chars = max(8, int(w / (fs_pt * 0.65)))
                            shown = ptxt[:max_chars] + ("…" if len(ptxt) > max_chars else "")
                            if cur_y < y + h + 4:
                                elems.append(
                                    f'<text x="{x + 6:.1f}" y="{cur_y:.1f}" font-family="Arial, sans-serif" '
                                    f'font-size="{fs_pt:.1f}" fill="{tclr}">{escape(shown)}</text>'
                                )
                            cur_y += fs_pt * 1.35

            # 顶部诚实水印条（绝不冒充 LibreOffice 真实渲染）
            elems.append(
                f'<rect x="0" y="{H - 18:.1f}" width="{W:.1f}" height="18" fill="#FEF3C7" opacity="0.92"/>'
                f'<text x="{W / 2:.1f}" y="{H - 5:.1f}" font-family="Arial, sans-serif" font-size="9" '
                f'fill="#92400E" text-anchor="middle">WIREFRAME FALLBACK PREVIEW (Slide {idx}) — NOT LIBREOFFICE RENDER</text>'
            )
            body_inner = "\n".join(elems)
            svg_content = (
                f'<?xml version="1.0" encoding="UTF-8"?>\n'
                f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W:.1f} {H:.1f}" width="{W:.0f}" height="{H:.0f}">\n'
                f'{body_inner}\n</svg>\n'
            )
            out_svg = preview_dir / f"wireframe_slide_{idx:02d}.svg"
            out_svg.write_text(svg_content, encoding="utf-8")
            svg_paths.append(str(out_svg))
            slide_svgs_data.append((idx, body_inner))

        # 生成总览拼板 SVG
        if slide_svgs_data:
            cols = 3 if len(slide_svgs_data) >= 3 else len(slide_svgs_data)
            rows = math.ceil(len(slide_svgs_data) / cols)
            scale = 0.34
            pad = 18.0
            tw, th = W * scale, H * scale
            ow = cols * tw + (cols + 1) * pad
            oh = rows * th + (rows + 1) * pad + 26
            parts = [
                f'<rect x="0" y="0" width="{ow:.1f}" height="{oh:.1f}" fill="#F1F5F9"/>',
                f'<text x="{pad:.1f}" y="20" font-family="Arial, sans-serif" font-size="13" font-weight="bold" fill="#92400E">'
                f'WIREFRAME OVERVIEW ({len(slide_svgs_data)} slides) — Fallback SVG (LibreOffice unavailable)</text>',
            ]
            for pos, (sidx, inner) in enumerate(slide_svgs_data):
                r, c = divmod(pos, cols)
                gx = pad + c * (tw + pad)
                gy = 30 + pad + r * (th + pad)
                parts.append(f'<g transform="translate({gx:.1f},{gy:.1f}) scale({scale:.4f})">{inner}</g>')
            ov_path = preview_dir / "wireframe_overview.svg"
            ov_path.write_text(
                f'<?xml version="1.0" encoding="UTF-8"?>\n'
                f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {ow:.1f} {oh:.1f}" width="{ow:.0f}" height="{oh:.0f}">\n'
                + "\n".join(parts) + "\n</svg>\n",
                encoding="utf-8",
            )
            svg_paths.append(str(ov_path))
    return svg_paths


def render_deck(pptx_path: Path, preview_dir: Path, out_report: Path) -> dict[str, Any]:
    preview_dir.mkdir(parents=True, exist_ok=True)
    tools = detect_tools()
    used_fonts = collect_pptx_fonts(pptx_path)
    font_audit = audit_fonts(used_fonts, tools)

    soffice = tools["cli_commands"].get("libreoffice") or tools["cli_commands"].get("soffice")
    pdf_path = preview_dir / (pptx_path.stem + ".pdf")
    png_paths: list[str] = []
    svg_paths: list[str] = []
    render_status = "unavailable_fallback_svg"
    note = ""

    if soffice and pptx_path.exists():
        try:
            proc = subprocess.run(
                [soffice, "--headless", "--convert-to", "pdf", "--outdir", str(preview_dir), str(pptx_path)],
                capture_output=True, text=True, timeout=120,
            )
            if proc.returncode == 0 and pdf_path.exists() and pdf_path.stat().st_size > 0:
                render_status = "rendered_pdf_only"
                pdftoppm = tools["cli_commands"].get("pdftoppm")
                if pdftoppm:
                    prefix = preview_dir / "slide"
                    p2 = subprocess.run(
                        [pdftoppm, "-png", "-r", "150", str(pdf_path), str(prefix)],
                        capture_output=True, text=True, timeout=120,
                    )
                    if p2.returncode == 0:
                        png_paths = sorted(str(p) for p in preview_dir.glob("slide-*.png"))
                        if png_paths:
                            render_status = "rendered_pdf_and_png"
                elif tools["python_modules"].get("fitz"):
                    import fitz  # type: ignore
                    doc = fitz.open(str(pdf_path))
                    for i, page in enumerate(doc, 1):
                        pix = page.get_pixmap(dpi=150)
                        out_png = preview_dir / f"slide-{i:02d}.png"
                        pix.save(str(out_png))
                        png_paths.append(str(out_png))
                    doc.close()
                    if png_paths:
                        render_status = "rendered_pdf_and_png"
                note = (
                    f"已通过 {Path(soffice).name} 真实导出 PDF 与 {len(png_paths)} 张 PNG。"
                    if render_status == "rendered_pdf_and_png"
                    else f"已通过 {Path(soffice).name} 导出 PDF，但缺少 pdftoppm/fitz 未能栅格化 PNG。"
                )
            else:
                note = f"LibreOffice 转换未产出 PDF (rc={proc.returncode}): {(proc.stderr or proc.stdout)[:240]}"
        except Exception as exc:
            note = f"LibreOffice 转换异常: {exc}"
    else:
        note = "当前环境无 libreoffice/soffice，已诚实降级为 XML 反解析 SVG 线框预览（非真实渲染图）。"

    # 若未能完成真实 PDF+PNG 渲染，导出 SVG 线框预览供几何检查
    if render_status == "unavailable_fallback_svg" and pptx_path.exists():
        svg_paths = _export_wireframe_svgs(pptx_path, preview_dir)

    report = {
        "schema_version": "1.0",
        "generated_at": utc_now_iso(),
        "pptx_path": str(pptx_path),
        "render_status": render_status,
        "pdf_path": str(pdf_path) if pdf_path.exists() else "",
        "png_paths": png_paths,
        "fallback_svg_paths": svg_paths,
        "renderer_command": soffice or "",
        "used_fonts": used_fonts,
        "missing_fonts": font_audit["missing_fonts"],
        "font_check_status": font_audit["font_check_status"],
        "font_note": font_audit["note"],
        "note": note,
    }
    write_json(out_report, report)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="将 .pptx 渲染为 PDF/PNG 并检查字体风险（无工具时诚实降级 SVG 线框）")
    parser.add_argument("--pptx", required=True, help="目标 .pptx 路径")
    parser.add_argument("--out-dir", required=True, help="预览输出目录")
    parser.add_argument("--out-report", required=True, help="输出 render_report.json 路径")
    args = parser.parse_args()

    rep = render_deck(Path(args.pptx), Path(args.out_dir), Path(args.out_report))
    print(
        f"[render_and_preview] status={rep['render_status']}, "
        f"pngs={len(rep['png_paths'])}, svgs={len(rep['fallback_svg_paths'])}, "
        f"missing_fonts={rep['missing_fonts']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
