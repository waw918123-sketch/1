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
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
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


def _load_pil_font(size: int) -> Any:
    from PIL import ImageFont  # type: ignore
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "C:/Windows/Fonts/arial.ttf",
        "C:/Windows/Fonts/msyh.ttc",
    ]
    for fp in candidates:
        if Path(fp).exists():
            try:
                return ImageFont.truetype(fp, size)
            except Exception:
                continue
    return ImageFont.load_default()


def analyze_pngs_and_build_overview(
    png_paths: list[str],
    preview_dir: Path,
    deck_title: str = "",
) -> dict[str, Any]:
    """用 PIL 检测异常空白/纯色/低对比页，并合成运行期 slides_overview.png 网格缩略总览图。"""
    try:
        from PIL import Image, ImageDraw  # type: ignore
    except Exception:
        return {
            "visual_audit_status": "unavailable_pil_missing",
            "overview_png_path": "",
            "blank_or_solid_slides": [],
            "low_contrast_slides": [],
            "per_slide_visual_stats": [],
            "visual_note": "缺少 Pillow (PIL)，跳过异常空白/低对比检测与 slides_overview.png 合成。",
        }

    valid_paths = [Path(p) for p in png_paths if Path(p).exists()]
    if not valid_paths:
        return {
            "visual_audit_status": "no_png_inputs",
            "overview_png_path": "",
            "blank_or_solid_slides": [],
            "low_contrast_slides": [],
            "per_slide_visual_stats": [],
            "visual_note": "无可用 PNG 进行视觉审计。",
        }

    stats: list[dict[str, Any]] = []
    blank_slides: list[int] = []
    low_contrast_slides: list[int] = []
    thumbs: list[tuple[int, Any, list[str]]] = []

    for idx, p in enumerate(valid_paths, 1):
        with Image.open(p) as im:
            rgb = im.convert("RGB")
            orig_w, orig_h = rgb.size
            # 降采样快速统计（零 numpy 依赖）
            probe = rgb.resize((160, max(1, int(160 * orig_h / max(orig_w, 1)))))
            gray = probe.convert("L")
            pixels_g = list(gray.getdata())
            n_px = max(len(pixels_g), 1)
            mean_g = sum(pixels_g) / n_px
            var_g = sum((x - mean_g) ** 2 for x in pixels_g) / n_px
            std_g = math.sqrt(var_g)
            sorted_g = sorted(pixels_g)
            p02 = sorted_g[int(0.02 * (n_px - 1))]
            p98 = sorted_g[int(0.98 * (n_px - 1))]
            contrast_range = p98 - p02
            near_white_ratio = sum(1 for x in pixels_g if x >= 245) / n_px
            # 量化 RGB 至 16 阶桶检测纯色占空比
            rgb_buckets = Counter((r // 16, g // 16, b // 16) for r, g, b in probe.getdata())
            dom_ratio = rgb_buckets.most_common(1)[0][1] / n_px

            flags: list[str] = []
            is_blank = std_g < 4.0 or dom_ratio > 0.992
            is_low_c = (not is_blank) and (contrast_range < 35 or std_g < 10.0)
            if is_blank:
                blank_slides.append(idx)
                flags.append("BLANK_OR_SOLID")
            elif is_low_c:
                low_contrast_slides.append(idx)
                flags.append("LOW_CONTRAST")

            stats.append({
                "slide_number": idx,
                "path": str(p),
                "width": orig_w,
                "height": orig_h,
                "mean_luma": round(mean_g, 2),
                "std_luma": round(std_g, 2),
                "contrast_range_p98_p02": contrast_range,
                "near_white_ratio": round(near_white_ratio, 4),
                "dominant_color_ratio": round(dom_ratio, 4),
                "flags": flags,
            })

            tw = 420
            th = max(1, int(tw * orig_h / max(orig_w, 1)))
            thumb = rgb.resize((tw, th), getattr(Image, "Resampling", Image).LANCZOS)
            thumbs.append((idx, thumb, flags))

    # 合成网格缩略总览图 slides_overview.png（仅写入运行期 preview_dir！）
    n = len(thumbs)
    cols = 2 if n <= 4 else (3 if n <= 9 else 4)
    rows = math.ceil(n / cols)
    tw, th = thumbs[0][1].size
    pad = 22
    header_h = 54
    label_h = 26
    canvas_w = cols * tw + (cols + 1) * pad
    canvas_h = header_h + rows * (th + label_h) + (rows + 1) * pad

    sheet = Image.new("RGB", (canvas_w, canvas_h), (226, 232, 240))
    draw = ImageDraw.Draw(sheet)
    font_hdr = _load_pil_font(18)
    font_lbl = _load_pil_font(13)

    draw.rectangle([0, 0, canvas_w, header_h], fill=(27, 54, 93))
    title_disp = (deck_title[:48] + "…") if len(deck_title) > 49 else (deck_title or "Academic Slides Overview")
    anom_txt = f" | Alerts: blank={len(blank_slides)}, low_contrast={len(low_contrast_slides)}" if (blank_slides or low_contrast_slides) else " | Visual Check: OK"
    draw.text((pad, 17), f"{title_disp} ({n} slides){anom_txt}", fill=(255, 255, 255), font=font_hdr)

    for pos, (sidx, thumb, flags) in enumerate(thumbs):
        r_i, c_i = divmod(pos, cols)
        gx = pad + c_i * (tw + pad)
        gy = header_h + pad + r_i * (th + label_h + pad)
        # 阴影与白底卡片
        draw.rectangle([gx + 2, gy + 2, gx + tw + 2, gy + th + label_h + 2], fill=(203, 213, 225))
        draw.rectangle([gx, gy, gx + tw, gy + th + label_h], fill=(255, 255, 255))
        sheet.paste(thumb, (gx, gy))
        border_clr = (220, 38, 38) if "BLANK_OR_SOLID" in flags else ((217, 119, 6) if "LOW_CONTRAST" in flags else (148, 163, 184))
        draw.rectangle([gx, gy, gx + tw, gy + th + label_h], outline=border_clr, width=2 if flags else 1)
        lbl = f"Slide {sidx:02d}" + (f"  [{','.join(flags)}]" if flags else "")
        draw.text((gx + 8, gy + th + 6), lbl, fill=(185, 28, 28) if "BLANK_OR_SOLID" in flags else ((146, 64, 14) if flags else (31, 41, 55)), font=font_lbl)

    preview_dir.mkdir(parents=True, exist_ok=True)
    ov_path = preview_dir / "slides_overview.png"
    sheet.save(str(ov_path), format="PNG")
    return {
        "visual_audit_status": "checked",
        "overview_png_path": str(ov_path),
        "blank_or_solid_slides": blank_slides,
        "low_contrast_slides": low_contrast_slides,
        "per_slide_visual_stats": stats,
        "visual_note": (
            f"已合成 {ov_path.name}（{n} 页）；未检出空白/纯色或低对比异常。"
            if not (blank_slides or low_contrast_slides)
            else f"已合成 {ov_path.name}；检出空白/纯色页={blank_slides}，低对比页={low_contrast_slides}，请重点复查！"
        ),
    }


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
            # 使用独立临时 UserInstallation 防止 Linux 并发运行锁冲突
            with tempfile.TemporaryDirectory(prefix="lo_profile_") as lo_prof:
                prof_uri = Path(lo_prof).as_uri()
                proc = subprocess.run(
                    [
                        soffice, "--headless",
                        f"-env:UserInstallation={prof_uri}",
                        "--convert-to", "pdf",
                        "--outdir", str(preview_dir),
                        str(pptx_path),
                    ],
                    capture_output=True, text=True, timeout=120,
                )
            if proc.returncode == 0 and pdf_path.exists() and pdf_path.stat().st_size > 0:
                render_status = "rendered_pdf_only"
                pdftoppm = tools["cli_commands"].get("pdftoppm")
                if pdftoppm:
                    # 清理旧渲染 PNG 防止页数缩减时残留旧页
                    for old_png in preview_dir.glob("slide-*.png"):
                        try:
                            old_png.unlink()
                        except OSError:
                            pass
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

    # 若完成真实 PNG 渲染，用 PIL 审计空白/低对比异常并合成 slides_overview.png
    visual_audit: dict[str, Any] = {
        "visual_audit_status": "skipped_no_real_png",
        "overview_png_path": "",
        "blank_or_solid_slides": [],
        "low_contrast_slides": [],
        "per_slide_visual_stats": [],
        "visual_note": "未生成真实 PNG，跳过 PIL 视觉异常检查与 slides_overview.png 合成。",
    }
    if render_status == "rendered_pdf_and_png" and png_paths:
        visual_audit = analyze_pngs_and_build_overview(png_paths, preview_dir, deck_title=pptx_path.stem)

    # 若未能完成真实 PDF+PNG 渲染，导出 SVG 线框预览供几何检查
    if render_status == "unavailable_fallback_svg" and pptx_path.exists():
        svg_paths = _export_wireframe_svgs(pptx_path, preview_dir)

    report = {
        "schema_version": "2.0",
        "generated_at": utc_now_iso(),
        "pptx_path": str(pptx_path),
        "render_status": render_status,
        "pdf_path": str(pdf_path) if pdf_path.exists() else "",
        "png_paths": png_paths,
        "overview_png_path": visual_audit["overview_png_path"],
        "visual_audit_status": visual_audit["visual_audit_status"],
        "blank_or_solid_slides": visual_audit["blank_or_solid_slides"],
        "low_contrast_slides": visual_audit["low_contrast_slides"],
        "per_slide_visual_stats": visual_audit["per_slide_visual_stats"],
        "visual_note": visual_audit["visual_note"],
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
    parser = argparse.ArgumentParser(description="将 .pptx 渲染为 PDF/PNG、执行 PIL 异常检测并合成 slides_overview.png")
    parser.add_argument("--pptx", required=True, help="目标 .pptx 路径")
    parser.add_argument("--out-dir", required=True, help="预览输出目录")
    parser.add_argument("--out-report", required=True, help="输出 render_report.json 路径")
    args = parser.parse_args()

    rep = render_deck(Path(args.pptx), Path(args.out_dir), Path(args.out_report))
    print(
        f"[render_and_preview] status={rep['render_status']}, "
        f"pngs={len(rep['png_paths'])}, overview={bool(rep['overview_png_path'])}, "
        f"blank={rep['blank_or_solid_slides']}, low_c={rep['low_contrast_slides']}, "
        f"svgs={len(rep['fallback_svg_paths'])}, missing_fonts={rep['missing_fonts']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
