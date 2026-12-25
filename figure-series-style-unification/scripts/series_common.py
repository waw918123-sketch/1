#!/usr/bin/env python3
"""系列图素材与风格统一公共工具库（纯 Python 3 标准库，兼容可选 PIL/matplotlib 增强）。"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import re
import shutil
import struct
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp", ".gif"}
VECTOR_EXTENSIONS = {".svg"}
RASTER_EMBED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
STYLE_DOC_EXTENSIONS = {".json", ".yaml", ".yml", ".toml", ".md", ".txt", ".csv"}
TEXT_READ_EXTENSIONS = {".json", ".md", ".txt", ".csv", ".tsv", ".svg", ".yaml", ".yml", ".toml"}

FORBIDDEN_COLORMAPS = ("jet", "rainbow", "hsv", "gist_rainbow", "nipy_spectral", "spectral")
FORBIDDEN_EFFECTS = ("3d_bevel", "heavy_drop_shadow", "lens_flare", "watermark", "neon_glow")

DEFAULT_STYLE_CORE: dict[str, Any] = {
    "palette": {
        "primary": "#0072b2",
        "secondary": "#009e73",
        "accent": "#d55e00",
        "highlight": "#e69f00",
        "neutral": "#64748b",
        "alert": "#cc79a7",
        "background": "#ffffff",
        "surface": "#f8fafc",
        "border": "#cbd5e1",
        "text_primary": "#0f172a",
        "text_secondary": "#475569",
        "edge": "#334155",
    },
    "typography": {
        "font_family_latin": "Arial, Helvetica, sans-serif",
        "font_family_cjk": "Noto Sans CJK SC, Microsoft YaHei, PingFang SC, SimHei, sans-serif",
        "font_stack": "Arial, Helvetica, Noto Sans CJK SC, Microsoft YaHei, PingFang SC, sans-serif",
        "font_sizes": {
            "title": 20,
            "subtitle": 13,
            "node_label": 12,
            "node_sublabel": 10,
            "edge_label": 10,
            "legend": 10,
            "annotation": 10,
        },
        "min_font_size": 9,
        "font_weight_title": "bold",
        "font_weight_body": "normal",
    },
    "strokes": {
        "frame": 1.5,
        "node": 1.6,
        "edge": 1.8,
        "accent_edge": 2.4,
        "divider": 1.0,
        "icon": 1.8,
    },
    "corner_radius": {
        "panel": 12,
        "node": 8,
        "badge": 4,
    },
    "arrow": {
        "style": "triangle",
        "size": 8,
        "head_width": 6,
    },
    "canvas_rules": {
        "default_width": 1200,
        "default_height": 680,
        "margin": 48,
        "grid_unit": 8,
        "min_node_gap": 36,
        "node_padding": 14,
        "preferred_dpi": 300,
    },
    "icon_style": "flat_outline_rounded_consistent_stroke",
    "forbidden_colormaps": list(FORBIDDEN_COLORMAPS),
    "forbidden_effects": list(FORBIDDEN_EFFECTS),
}

LOCKED_STYLE_KEYS = (
    "palette",
    "typography",
    "strokes",
    "corner_radius",
    "arrow",
    "canvas_rules",
    "icon_style",
    "forbidden_colormaps",
    "forbidden_effects",
)

CSS_NAMED_COLORS = {
    "white": "#ffffff",
    "black": "#000000",
    "red": "#ff0000",
    "green": "#008000",
    "blue": "#0000ff",
    "gray": "#808080",
    "grey": "#808080",
    "orange": "#ffa500",
    "yellow": "#ffff00",
    "purple": "#800080",
    "cyan": "#00ffff",
    "magenta": "#ff00ff",
    "silver": "#c0c0c0",
    "navy": "#000080",
    "teal": "#008080",
    "maroon": "#800000",
    "olive": "#808000",
    "lime": "#00ff00",
    "aqua": "#00ffff",
    "fuchsia": "#ff00ff",
}

HEX_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
RGB_RE = re.compile(r"^rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})(?:\s*,\s*[\d.]+)?\s*\)$", re.IGNORECASE)
NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")
SHAPE_TAGS = {"rect", "circle", "ellipse", "polygon", "polyline", "path", "line"}
ASSET_DIR_HINTS = {"asset", "assets", "icon", "icons", "material", "materials", "sprite", "sprites", "element", "elements", "symbol", "symbols"}
REF_DIR_HINTS = {"ref", "refs", "reference", "references", "style", "styles", "anchor", "anchors", "palette", "brand"}
REF_NAME_HINTS = ("ref", "reference", "style", "anchor", "palette", "template_style", "参考", "风格", "锚点")
FIG_DIR_HINTS = {"fig", "figs", "figure", "figures", "panel", "panels", "series", "chart", "charts", "diagram", "diagrams", "input_figures", "raw_figs", "raw"}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_text_safe(path: Path) -> tuple[str, dict[str, Any]]:
    """安全读取文本文件，自动识别 UTF-8/UTF-16/GB18030 并记录异常字符。"""
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        candidates = ["utf-8-sig"]
    elif raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        candidates = ["utf-16"]
    else:
        candidates = ["utf-8", "gb18030", "utf-16-le", "utf-16-be"]

    for enc in candidates:
        try:
            text = raw.decode(enc)
            return text, {"encoding": enc, "had_replacement": "\ufffd" in text, "bytes": len(raw)}
        except UnicodeDecodeError:
            continue

    text = raw.decode("utf-8", errors="replace")
    return text, {"encoding": "utf-8-replace", "had_replacement": True, "bytes": len(raw)}


def read_json(path: Path) -> Any:
    text, meta = read_text_safe(path)
    data = json.loads(text)
    if meta.get("had_replacement"):
        raise ValueError(f"JSON 文件包含损坏编码字符: {path.name}")
    return data


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    path.write_text(content, encoding="utf-8", newline="\n")


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def canonical_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def canonical_hash(data: Any) -> str:
    return hashlib.sha256(canonical_json(data).encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def compute_input_manifest(input_dir: Path) -> dict[str, Any]:
    """只读计算输入目录文件指纹，仅使用相对 POSIX 路径，避免记录宿主机绝对路径。"""
    files: dict[str, dict[str, Any]] = {}
    symlinks: list[str] = []
    if input_dir.exists() and input_dir.is_dir():
        for entry in sorted(input_dir.rglob("*"), key=lambda p: p.as_posix()):
            if "__pycache__" in entry.parts:
                continue
            rel = entry.relative_to(input_dir).as_posix()
            if entry.is_symlink():
                symlinks.append(rel)
                continue
            if entry.is_file():
                files[rel] = {
                    "size_bytes": entry.stat().st_size,
                    "sha256": sha256_file(entry),
                }
    return {
        "file_count": len(files),
        "symlinks": symlinks,
        "files": files,
        "manifest_sha256": canonical_hash(files),
    }


def _looks_like_case_dict(obj: Any) -> bool:
    if not isinstance(obj, dict):
        return False
    keys = set(obj.keys())
    return bool(keys & {"case_id", "output_contract", "figures", "series", "panels", "assets", "materials", "style_rules"})


def _is_path_in_hints(rel_posix: str, dir_hints: set[str]) -> bool:
    parts = [p.lower() for p in Path(rel_posix).parts[:-1]]
    return any(p in dir_hints for p in parts)


def discover_input_layout(input_dir: Path, manifest: dict[str, Any] | None = None) -> dict[str, Any]:
    """递归扫描输入目录，自动识别 case.json、task.md、参考图、已有系列图与可用素材（不写死固定文件名）。"""
    mf = manifest or compute_input_manifest(input_dir)
    all_rels = sorted(mf.get("files", {}).keys())

    # 1. 自动识别 case JSON
    case_candidates: list[tuple[int, int, str, dict[str, Any]]] = []
    for rel in all_rels:
        p = Path(rel)
        if p.suffix.lower() != ".json":
            continue
        name_low = p.name.lower()
        depth = len(p.parts) - 1
        priority = 0 if name_low == "case.json" else (1 if "case" in name_low else 2)
        if priority == 2 and depth > 2:
            continue
        try:
            data = read_json(input_dir / rel)
        except Exception:  # noqa: BLE001
            continue
        if priority == 0 or (priority in (1, 2) and _looks_like_case_dict(data)):
            case_candidates.append((priority, depth, rel, data if isinstance(data, dict) else {}))

    case_candidates.sort(key=lambda t: (t[0], t[1], t[2]))
    case_rel = case_candidates[0][2] if case_candidates else None
    case_data = case_candidates[0][3] if case_candidates else {}

    # 2. 自动识别 task.md / 说明文档
    task_candidates: list[tuple[int, int, str]] = []
    for rel in all_rels:
        p = Path(rel)
        if p.suffix.lower() != ".md":
            continue
        name_low = p.name.lower()
        depth = len(p.parts) - 1
        if name_low == "task.md":
            task_candidates.append((0, depth, rel))
        elif "task" in name_low or "prompt" in name_low or "brief" in name_low:
            task_candidates.append((1, depth, rel))
        elif name_low.startswith("readme"):
            task_candidates.append((2, depth, rel))
    task_candidates.sort()
    task_rel = task_candidates[0][2] if task_candidates else None

    def _norm_ref(val: str) -> str:
        return Path(str(val).replace("\\", "/")).as_posix().lstrip("./")

    # 收集 case.json 中显式引用的路径
    explicit_asset_rels: set[str] = set()
    for raw_a in (case_data.get("assets") or case_data.get("materials") or case_data.get("objects") or []):
        if isinstance(raw_a, dict):
            ap = raw_a.get("path") or raw_a.get("file") or raw_a.get("source")
            if ap:
                explicit_asset_rels.add(_norm_ref(str(ap)))
        elif isinstance(raw_a, str):
            explicit_asset_rels.add(_norm_ref(raw_a))

    explicit_fig_rels: set[str] = set()
    for raw_f in (case_data.get("figures") or case_data.get("series") or case_data.get("panels") or []):
        if isinstance(raw_f, dict):
            fp = raw_f.get("source_file") or raw_f.get("file") or raw_f.get("path")
            if fp:
                explicit_fig_rels.add(_norm_ref(str(fp)))

    explicit_ref_rels: set[str] = set()
    ref_field = case_data.get("reference_images") or case_data.get("style_references") or case_data.get("reference_image")
    if isinstance(ref_field, str):
        explicit_ref_rels.add(_norm_ref(ref_field))
    elif isinstance(ref_field, list):
        for r in ref_field:
            if isinstance(r, str):
                explicit_ref_rels.add(_norm_ref(r))
            elif isinstance(r, dict):
                rp = r.get("path") or r.get("file") or r.get("source")
                if rp:
                    explicit_ref_rels.add(_norm_ref(str(rp)))
    ref_style_obj = case_data.get("style_rules") or case_data.get("reference_style") or case_data.get("style") or {}
    if isinstance(ref_style_obj, dict):
        for rk in ("reference_image", "anchor_image", "style_reference"):
            rv = ref_style_obj.get(rk)
            if isinstance(rv, str) and rv.strip():
                explicit_ref_rels.add(_norm_ref(rv))

    # 3. 分类其他文件
    reference_images: list[str] = []
    existing_svgs: list[str] = []
    existing_rasters: list[str] = []
    asset_files: list[str] = []
    style_docs: list[str] = []

    for rel in all_rels:
        if rel == case_rel or rel == task_rel:
            continue
        p = Path(rel)
        ext = p.suffix.lower()
        norm_rel = p.as_posix()
        stem_low = p.stem.lower()
        is_in_ref_dir = _is_path_in_hints(norm_rel, REF_DIR_HINTS)
        is_in_asset_dir = _is_path_in_hints(norm_rel, ASSET_DIR_HINTS)
        is_in_fig_dir = _is_path_in_hints(norm_rel, FIG_DIR_HINTS)
        name_looks_ref = any(tok in stem_low for tok in REF_NAME_HINTS)

        if ext in VECTOR_EXTENSIONS:
            if norm_rel in explicit_fig_rels:
                existing_svgs.append(norm_rel)
            elif norm_rel in explicit_asset_rels or (is_in_asset_dir and not is_in_fig_dir):
                asset_files.append(norm_rel)
            else:
                existing_svgs.append(norm_rel)
        elif ext in IMAGE_EXTENSIONS:
            if norm_rel in explicit_ref_rels or is_in_ref_dir or (name_looks_ref and not is_in_asset_dir):
                reference_images.append(norm_rel)
            elif norm_rel in explicit_fig_rels:
                existing_rasters.append(norm_rel)
            elif norm_rel in explicit_asset_rels or (is_in_asset_dir and not is_in_fig_dir):
                asset_files.append(norm_rel)
            else:
                existing_rasters.append(norm_rel)
        elif ext in STYLE_DOC_EXTENSIONS:
            style_docs.append(norm_rel)

    return {
        "case_rel": case_rel,
        "case_data": case_data,
        "task_rel": task_rel,
        "reference_images": sorted(dict.fromkeys(reference_images)),
        "existing_svgs": sorted(dict.fromkeys(existing_svgs)),
        "existing_rasters": sorted(dict.fromkeys(existing_rasters)),
        "asset_files": sorted(dict.fromkeys(asset_files)),
        "style_docs": sorted(dict.fromkeys(style_docs)),
        "manifest": mf,
    }


def normalize_color(value: str | None) -> str | None:
    if not value:
        return None
    s = value.strip().lower()
    if s in ("none", "transparent", "inherit", "currentcolor"):
        return None
    if s.startswith("url("):
        return None
    if s in CSS_NAMED_COLORS:
        return CSS_NAMED_COLORS[s]
    m_hex = HEX_RE.match(s)
    if m_hex:
        h = m_hex.group(1)
        if len(h) == 3:
            h = "".join(ch * 2 for ch in h)
        elif len(h) == 8:
            h = h[:6]
        return f"#{h.lower()}"
    m_rgb = RGB_RE.match(s)
    if m_rgb:
        r, g, b = (max(0, min(255, int(m_rgb.group(i)))) for i in (1, 2, 3))
        return f"#{r:02x}{g:02x}{b:02x}"
    return None


def hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    norm = normalize_color(hex_color)
    if not norm:
        raise ValueError(f"非法颜色值: {hex_color}")
    return int(norm[1:3], 16), int(norm[3:5], 16), int(norm[5:7], 16)


def rgb_to_hex(r: int, g: int, b: int) -> str:
    return f"#{max(0, min(255, int(round(r)))):02x}{max(0, min(255, int(round(g)))):02x}{max(0, min(255, int(round(b)))):02x}"


def _srgb_ch_to_linear(ch: float) -> float:
    c = max(0.0, min(1.0, ch))
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _linear_ch_to_srgb(c: float) -> float:
    c = max(0.0, min(1.0, c))
    return 12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055


def _cbrt(x: float) -> float:
    return math.copysign(abs(x) ** (1.0 / 3.0), x)


def srgb_to_oklab(r: int, g: int, b: int) -> tuple[float, float, float]:
    """将 sRGB (0..255) 转为 Björn Ottosson Oklab (L, a, b)。"""
    rl, gl, bl = _srgb_ch_to_linear(r / 255.0), _srgb_ch_to_linear(g / 255.0), _srgb_ch_to_linear(b / 255.0)
    l_ = _cbrt(0.4122214708 * rl + 0.5363325363 * gl + 0.0514459929 * bl)
    m_ = _cbrt(0.2119034982 * rl + 0.6806995451 * gl + 0.1073969566 * bl)
    s_ = _cbrt(0.0883024619 * rl + 0.2817188376 * gl + 0.6299787005 * bl)
    return (
        0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_,
        1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_,
        0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_,
    )


def oklab_to_srgb(L: float, a: float, b: float) -> tuple[int, int, int]:
    """将 Oklab (L, a, b) 转回 sRGB (0..255)，越界分量钳制至色域边界。"""
    l_ = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m_ = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s_ = (L - 0.0894841775 * a - 1.2914855480 * b) ** 3
    rl = 4.0767416621 * l_ - 3.3077115913 * m_ + 0.2309699292 * s_
    gl = -1.2684380046 * l_ + 2.6097574011 * m_ - 0.3413193965 * s_
    bl = -0.0041960863 * l_ - 0.7034186147 * m_ + 1.7076147010 * s_
    return (
        int(round(_linear_ch_to_srgb(rl) * 255.0)),
        int(round(_linear_ch_to_srgb(gl) * 255.0)),
        int(round(_linear_ch_to_srgb(bl) * 255.0)),
    )


def hex_to_oklab(hex_color: str) -> tuple[float, float, float]:
    return srgb_to_oklab(*hex_to_rgb(hex_color))


def oklab_to_hex(L: float, a: float, b: float) -> str:
    return rgb_to_hex(*oklab_to_srgb(L, a, b))


def oklab_delta_e(lab1: tuple[float, float, float], lab2: tuple[float, float, float]) -> float:
    return math.sqrt((lab1[0] - lab2[0]) ** 2 + (lab1[1] - lab2[1]) ** 2 + (lab1[2] - lab2[2]) ** 2)


def srgb_to_cielab(r: int, g: int, b: int) -> tuple[float, float, float]:
    """将 sRGB (0..255) 转为 D65 白点 CIE L*a*b*。"""
    rl, gl, bl = _srgb_ch_to_linear(r / 255.0), _srgb_ch_to_linear(g / 255.0), _srgb_ch_to_linear(b / 255.0)
    x = (0.4124564 * rl + 0.3575761 * gl + 0.1804375 * bl) / 0.95047
    y = 0.2126729 * rl + 0.7151522 * gl + 0.0721750 * bl
    z = (0.0193339 * rl + 0.1191920 * gl + 0.9503041 * bl) / 1.08883
    d = 6.0 / 29.0
    f = lambda t: t ** (1.0 / 3.0) if t > d ** 3 else t / (3.0 * d * d) + 4.0 / 29.0
    fx, fy, fz = f(x), f(y), f(z)
    return 116.0 * fy - 16.0, 500.0 * (fx - fy), 200.0 * (fy - fz)


def delta_e_cie2000_lab(lab1: tuple[float, float, float], lab2: tuple[float, float, float]) -> float:
    """Sharma-Wu-Dalal (2005) 精确 CIEDE2000 色差公式（kL=kC=kH=1）。"""
    L1, a1, b1 = lab1
    L2, a2, b2 = lab2
    c1, c2 = math.hypot(a1, b1), math.hypot(a2, b2)
    c_bar7 = ((c1 + c2) * 0.5) ** 7
    g = 0.5 * (1.0 - math.sqrt(c_bar7 / (c_bar7 + 25.0 ** 7)))
    a1p, a2p = (1.0 + g) * a1, (1.0 + g) * a2
    c1p, c2p = math.hypot(a1p, b1), math.hypot(a2p, b2)

    def _hp(bp: float, ap: float) -> float:
        if bp == 0.0 and ap == 0.0:
            return 0.0
        ang = math.degrees(math.atan2(bp, ap))
        return ang + 360.0 if ang < 0.0 else ang

    h1p, h2p = _hp(b1, a1p), _hp(b2, a2p)
    dLp = L2 - L1
    dCp = c2p - c1p
    if c1p * c2p == 0.0:
        dhp = 0.0
    elif abs(h2p - h1p) <= 180.0:
        dhp = h2p - h1p
    else:
        dhp = (h2p - h1p - 360.0) if (h2p - h1p) > 180.0 else (h2p - h1p + 360.0)
    dHp = 2.0 * math.sqrt(c1p * c2p) * math.sin(math.radians(dhp * 0.5))

    Lbp = 0.5 * (L1 + L2)
    Cbp = 0.5 * (c1p + c2p)
    if c1p * c2p == 0.0:
        Hbp = h1p + h2p
    elif abs(h1p - h2p) <= 180.0:
        Hbp = 0.5 * (h1p + h2p)
    else:
        Hbp = 0.5 * (h1p + h2p + (360.0 if (h1p + h2p) < 360.0 else -360.0))

    t = (
        1.0
        - 0.17 * math.cos(math.radians(Hbp - 30.0))
        + 0.24 * math.cos(math.radians(2.0 * Hbp))
        + 0.32 * math.cos(math.radians(3.0 * Hbp + 6.0))
        - 0.20 * math.cos(math.radians(4.0 * Hbp - 63.0))
    )
    sl = 1.0 + (0.015 * (Lbp - 50.0) ** 2) / math.sqrt(20.0 + (Lbp - 50.0) ** 2)
    sc = 1.0 + 0.045 * Cbp
    sh = 1.0 + 0.015 * Cbp * t
    dtheta = 30.0 * math.exp(-(((Hbp - 275.0) / 25.0) ** 2))
    Cbp7 = Cbp ** 7
    rt = -2.0 * math.sqrt(Cbp7 / (Cbp7 + 25.0 ** 7)) * math.sin(math.radians(2.0 * dtheta))
    return math.sqrt((dLp / sl) ** 2 + (dCp / sc) ** 2 + (dHp / sh) ** 2 + rt * (dCp / sc) * (dHp / sh))


def delta_e_cie2000(hex_a: str, hex_b: str) -> float:
    return delta_e_cie2000_lab(srgb_to_cielab(*hex_to_rgb(hex_a)), srgb_to_cielab(*hex_to_rgb(hex_b)))


_CVD_MATRICES = {
    # Viénot 1999 线性 RGB 简化模拟矩阵（红绿色盲高频场景）
    "protanopia": (
        (0.152286, 1.052583, -0.204868),
        (0.114503, 0.786281, 0.099216),
        (-0.003882, -0.048116, 1.051998),
    ),
    "deuteranopia": (
        (0.367322, 0.860646, -0.227968),
        (0.280085, 0.672501, 0.047413),
        (-0.011820, 0.042940, 0.968881),
    ),
}


def simulate_cvd_hex(hex_color: str, mode: str = "deuteranopia") -> str:
    mat = _CVD_MATRICES.get(mode, _CVD_MATRICES["deuteranopia"])
    rl, gl, bl = (_srgb_ch_to_linear(c / 255.0) for c in hex_to_rgb(hex_color))
    nr = mat[0][0] * rl + mat[0][1] * gl + mat[0][2] * bl
    ng = mat[1][0] * rl + mat[1][1] * gl + mat[1][2] * bl
    nb = mat[2][0] * rl + mat[2][1] * gl + mat[2][2] * bl
    return rgb_to_hex(_linear_ch_to_srgb(nr) * 255.0, _linear_ch_to_srgb(ng) * 255.0, _linear_ch_to_srgb(nb) * 255.0)


def cvd_min_delta_e(hex_a: str, hex_b: str) -> float:
    """返回正常视觉与红/绿色盲模拟下两色的最小 CIEDE2000 距离。"""
    return min(
        delta_e_cie2000(hex_a, hex_b),
        delta_e_cie2000(simulate_cvd_hex(hex_a, "deuteranopia"), simulate_cvd_hex(hex_b, "deuteranopia")),
        delta_e_cie2000(simulate_cvd_hex(hex_a, "protanopia"), simulate_cvd_hex(hex_b, "protanopia")),
    )


def ensure_contrast_hex(fg_hex: str, bg_hex: str, min_ratio: float = 4.5) -> str:
    """在 Oklab 空间固定色相与相对色度，二分调整亮度 L 以确保 WCAG 对比度 >= min_ratio。"""
    fg = normalize_color(fg_hex) or "#0f172a"
    bg = normalize_color(bg_hex) or "#ffffff"
    if contrast_ratio(fg, bg) >= min_ratio:
        return fg
    L0, a0, b0 = hex_to_oklab(fg)
    bg_lum = relative_luminance(bg)
    directions = ((0.0, L0), (L0, 1.0)) if bg_lum >= 0.5 else ((L0, 1.0), (0.0, L0))
    for lo_init, hi_init in directions:
        extreme_hex = oklab_to_hex(lo_init if bg_lum >= 0.5 else hi_init, a0 * 0.6, b0 * 0.6)
        if contrast_ratio(extreme_hex, bg) < min_ratio:
            continue
        lo, hi = lo_init, hi_init
        best = extreme_hex
        for _ in range(18):
            mid = 0.5 * (lo + hi)
            cand = oklab_to_hex(mid, a0 * (0.75 + 0.25 * (mid / max(0.05, L0)) if mid <= L0 else 0.7), b0 * (0.75 + 0.25 * (mid / max(0.05, L0)) if mid <= L0 else 0.7))
            if contrast_ratio(cand, bg) >= min_ratio:
                best = cand
                if bg_lum >= 0.5:
                    lo = mid  # 尽量贴近原亮度
                else:
                    hi = mid
            else:
                if bg_lum >= 0.5:
                    hi = mid
                else:
                    lo = mid
        return best
    return "#0f172a" if bg_lum >= 0.5 else "#ffffff"


def optimize_palette_cvd(roles_hex: dict[str, str], target_min_de: float = 12.0, bg_hex: str = "#ffffff") -> dict[str, str]:
    """贪心拉大分类角色色间的最小 CVD CIEDE2000（微调 Oklab 亮度与色相角）。"""
    out = {k: normalize_color(v) or v for k, v in roles_hex.items()}
    keys = [k for k in ("primary", "secondary", "accent", "highlight", "alert") if k in out]
    if len(keys) < 2:
        return out

    def _pair_min(cand_map: dict[str, str]) -> float:
        return min(cvd_min_delta_e(cand_map[keys[i]], cand_map[keys[j]]) for i in range(len(keys)) for j in range(i + 1, len(keys)))

    def _worst_pair(cand_map: dict[str, str]) -> tuple[str, str, float]:
        best_val = 999.0
        best_pair = (keys[0], keys[1])
        for i in range(len(keys)):
            for j in range(i + 1, len(keys)):
                d = cvd_min_delta_e(cand_map[keys[i]], cand_map[keys[j]])
                if d < best_val:
                    best_val = d
                    best_pair = (keys[i], keys[j])
        return best_pair[0], best_pair[1], best_val

    for _ in range(10):
        k1, k2, cur_min = _worst_pair(out)
        if cur_min >= target_min_de:
            break
        improved = False
        best_score = cur_min
        best_k = k2
        best_hx = out[k2]
        # 优先调整非 primary 的颜色，避免破坏参考图第一主色识别
        for target_k in (k2, k1):
            if target_k == "primary" and k2 != "primary":
                continue
            L, a, b = hex_to_oklab(out[target_k])
            chroma = math.hypot(a, b)
            hue = math.atan2(b, a)
            for dL in (-0.12, -0.06, 0.0, 0.06, 0.12):
                nL = max(0.30, min(0.76, L + dL))
                for dh_deg in (-22.0, -10.0, 0.0, 10.0, 22.0):
                    if dL == 0.0 and dh_deg == 0.0:
                        continue
                    nh = hue + math.radians(dh_deg)
                    cand_hx = oklab_to_hex(nL, chroma * math.cos(nh), chroma * math.sin(nh))
                    if contrast_ratio(cand_hx, bg_hex) < 2.2:
                        continue
                    trial = dict(out)
                    trial[target_k] = cand_hx
                    sc = _pair_min(trial)
                    if sc > best_score + 0.35:
                        best_score = sc
                        best_k = target_k
                        best_hx = cand_hx
                        improved = True
        if not improved:
            break
        out[best_k] = best_hx
    return out


def hungarian_min_cost(cost: list[list[float]]) -> list[tuple[int, int]]:
    """纯标准库 Kuhn-Munkres (Hungarian) 全局最小代价二分匹配，支持矩形矩阵 (n <= m)。"""
    n = len(cost)
    if n == 0:
        return []
    m = len(cost[0])
    transposed = n > m
    if transposed:
        mat = [[cost[i][j] for i in range(n)] for j in range(m)]
        rows, cols = m, n
    else:
        mat = cost
        rows, cols = n, m
    u = [0.0] * (rows + 1)
    v = [0.0] * (cols + 1)
    p = [0] * (cols + 1)
    way = [0] * (cols + 1)
    for i in range(1, rows + 1):
        p[0] = i
        j0 = 0
        minv = [float("inf")] * (cols + 1)
        used = [False] * (cols + 1)
        while True:
            used[j0] = True
            i0 = p[j0]
            delta = float("inf")
            j1 = 0
            for j in range(1, cols + 1):
                if not used[j]:
                    cur = mat[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j] = cur
                        way[j] = j0
                    if minv[j] < delta:
                        delta = minv[j]
                        j1 = j
            for j in range(cols + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    pairs: list[tuple[int, int]] = []
    for j in range(1, cols + 1):
        if p[j] > 0:
            r_idx, c_idx = p[j] - 1, j - 1
            pairs.append((c_idx, r_idx) if transposed else (r_idx, c_idx))
    pairs.sort()
    return pairs


def oklab_kmeans_pp(
    samples: list[tuple[float, float, float]],
    weights: list[float],
    k: int,
    max_iter: int = 25,
) -> tuple[list[tuple[float, float, float]], list[int], float]:
    """确定性 Oklab 加权 K-means++（固定首中心=最大权重样本，最远加权距离选余下中心）。"""
    n = len(samples)
    if n == 0 or k <= 0:
        return [], [], 0.0
    k = min(k, n)
    # 确定性选首中心：加权最大（打破平局取坐标字典序）
    first = max(range(n), key=lambda i: (weights[i], samples[i]))
    centers: list[tuple[float, float, float]] = [samples[first]]
    chosen = {first}
    while len(centers) < k:
        best_i = -1
        best_score = -1.0
        for i in range(n):
            if i in chosen:
                continue
            d2 = min((samples[i][0] - c[0]) ** 2 + (samples[i][1] - c[1]) ** 2 + (samples[i][2] - c[2]) ** 2 for c in centers)
            sc = weights[i] * d2
            if sc > best_score:
                best_score = sc
                best_i = i
        if best_i < 0:
            break
        centers.append(samples[best_i])
        chosen.add(best_i)

    labels = [0] * n
    inertia = 0.0
    for _ in range(max_iter):
        changed = False
        inertia = 0.0
        for i in range(n):
            si = samples[i]
            best_c = 0
            best_d2 = float("inf")
            for ci, c in enumerate(centers):
                d2 = (si[0] - c[0]) ** 2 + (si[1] - c[1]) ** 2 + (si[2] - c[2]) ** 2
                if d2 < best_d2:
                    best_d2 = d2
                    best_c = ci
            if labels[i] != best_c:
                labels[i] = best_c
                changed = True
            inertia += weights[i] * best_d2
        new_centers: list[tuple[float, float, float]] = []
        for ci in range(len(centers)):
            w_sum = 0.0
            s0 = s1 = s2 = 0.0
            for i in range(n):
                if labels[i] == ci:
                    wi = weights[i]
                    w_sum += wi
                    s0 += wi * samples[i][0]
                    s1 += wi * samples[i][1]
                    s2 += wi * samples[i][2]
            new_centers.append((s0 / w_sum, s1 / w_sum, s2 / w_sum) if w_sum > 0 else centers[ci])
        centers = new_centers
        if not changed:
            break
    return centers, labels, inertia


def silhouette_score_weighted(samples: list[tuple[float, float, float]], weights: list[float], labels: list[int], k: int) -> float:
    """在 Oklab 样本集合上计算加权平均轮廓系数 [-1, 1]。"""
    n = len(samples)
    if n <= k or k < 2:
        return 0.0
    clusters = {ci: [i for i in range(n) if labels[i] == ci] for ci in range(k)}
    if sum(1 for idxs in clusters.values() if idxs) < 2:
        return 0.0
    total_w = sum(weights) or 1.0
    sil_sum = 0.0
    for i in range(n):
        ci = labels[i]
        own = clusters[ci]
        if len(own) <= 1:
            continue
        ow_sum = sum(weights[j] for j in own if j != i)
        a_i = (sum(weights[j] * oklab_delta_e(samples[i], samples[j]) for j in own if j != i) / ow_sum) if ow_sum > 0 else 0.0
        b_i = float("inf")
        for cj, idxs in clusters.items():
            if cj == ci or not idxs:
                continue
            cw_sum = sum(weights[j] for j in idxs) or 1.0
            d_c = sum(weights[j] * oklab_delta_e(samples[i], samples[j]) for j in idxs) / cw_sum
            if d_c < b_i:
                b_i = d_c
        denom = max(a_i, b_i)
        if denom > 1e-12:
            sil_sum += weights[i] * ((b_i - a_i) / denom)
    return sil_sum / total_w


def bhattacharyya_distance(dist_p: dict[str, float], dist_q: dict[str, float]) -> float:
    keys = set(dist_p) | set(dist_q)
    bc = sum(math.sqrt(max(0.0, dist_p.get(k, 0.0)) * max(0.0, dist_q.get(k, 0.0))) for k in keys)
    return -math.log(max(1e-9, min(1.0, bc))) if bc > 0 else 4.0


def sliced_wasserstein_oklab(dist_p: dict[str, float], dist_q: dict[str, float]) -> float:
    """纯标准库 Oklab 颜色分布 Sliced Wasserstein 距离（12 个确定性球面方向 1D W1 平均）。"""
    if not dist_p and not dist_q:
        return 0.0
    if not dist_p or not dist_q:
        return 1.0
    pts_p = [(hex_to_oklab(hx), float(w)) for hx, w in dist_p.items() if w > 0 and normalize_color(hx)]
    pts_q = [(hex_to_oklab(hx), float(w)) for hx, w in dist_q.items() if w > 0 and normalize_color(hx)]
    sp = sum(w for _, w in pts_p) or 1.0
    sq = sum(w for _, w in pts_q) or 1.0
    pts_p = [(lab, w / sp) for lab, w in pts_p]
    pts_q = [(lab, w / sq) for lab, w in pts_q]
    # 12 个均匀确定性单位向量（Fibonacci sphere）
    dirs: list[tuple[float, float, float]] = []
    golden = math.pi * (3.0 - math.sqrt(5.0))
    for i in range(12):
        y = 1.0 - (i / 11.0) * 2.0
        r = math.sqrt(max(0.0, 1.0 - y * y))
        th = golden * i
        dirs.append((math.cos(th) * r, y, math.sin(th) * r))

    total_w1 = 0.0
    for dx, dy, dz in dirs:
        ap = sorted((lab[0] * dx + lab[1] * dy + lab[2] * dz, w) for lab, w in pts_p)
        aq = sorted((lab[0] * dx + lab[1] * dy + lab[2] * dz, w) for lab, w in pts_q)
        ip = iq = 0
        cp = ap[0][1]
        cq = aq[0][1]
        w1 = 0.0
        prev_c = 0.0
        while ip < len(ap) and iq < len(aq):
            nxt_c = min(cp, cq)
            w1 += abs(ap[ip][0] - aq[iq][0]) * (nxt_c - prev_c)
            prev_c = nxt_c
            if cp <= cq:
                ip += 1
                cp += ap[ip][1] if ip < len(ap) else 0.0
            else:
                iq += 1
                cq += aq[iq][1] if iq < len(aq) else 0.0
        total_w1 += w1
    return total_w1 / len(dirs)


def shannon_entropy(counts: dict[Any, float]) -> float:
    total = sum(v for v in counts.values() if v > 0)
    if total <= 0:
        return 0.0
    return -sum((v / total) * math.log2(v / total) for v in counts.values() if v > 0)


def coeff_of_variation(values: list[float]) -> float:
    if len(values) < 2:
        return 0.0
    mean = sum(values) / len(values)
    if abs(mean) < 1e-9:
        return 0.0
    var = sum((x - mean) ** 2 for x in values) / len(values)
    return math.sqrt(var) / abs(mean)


def align_to_grid(val: float, grid_unit: float = 8.0) -> float:
    gu = max(1.0, float(grid_unit))
    return round(val / gu) * gu


def rgb_saturation(r: int, g: int, b: int) -> float:
    mx, mn = max(r, g, b), min(r, g, b)
    if mx == 0:
        return 0.0
    return (mx - mn) / mx


def color_distance(hex_a: str, hex_b: str) -> float:
    """CIEDE2000 感知色差（替代简单加权 RGB 欧氏距离）。"""
    return delta_e_cie2000(hex_a, hex_b)


def nearest_color(target_hex: str, candidates: list[str]) -> str:
    if not candidates:
        return target_hex
    return min(candidates, key=lambda c: delta_e_cie2000(target_hex, c))


def relative_luminance(hex_color: str) -> float:
    def _lin(ch: int) -> float:
        c = ch / 255.0
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = hex_to_rgb(hex_color)
    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def contrast_ratio(color_a: str, color_b: str) -> float:
    la = relative_luminance(color_a)
    lb = relative_luminance(color_b)
    hi, lo = max(la, lb), min(la, lb)
    return round((hi + 0.05) / (lo + 0.05), 2)


def is_rainbow_like_name(name: str) -> bool:
    low = name.strip().lower()
    return any(tok in low for tok in FORBIDDEN_COLORMAPS)


def build_series_color_remap(source_colors: list[str], palette: dict[str, str]) -> dict[str, str]:
    """基于 CIEDE2000 + 语义亮度保留 + Hungarian 最优二分匹配构建跨图确定性颜色映射（防多色塌缩）。"""
    approved = extract_palette_from_hex_map(palette)
    bg = normalize_color(palette.get("background")) or "#ffffff"
    surface = normalize_color(palette.get("surface")) or "#f8fafc"
    border = normalize_color(palette.get("border")) or "#cbd5e1"
    neutral = normalize_color(palette.get("neutral")) or "#64748b"
    edge = normalize_color(palette.get("edge")) or "#334155"
    text_primary = normalize_color(palette.get("text_primary")) or "#0f172a"

    chromatic_roles = [
        normalize_color(palette.get(r))
        for r in ("primary", "secondary", "accent", "highlight", "alert")
    ]
    chromatic_pool = [c for c in dict.fromkeys(chromatic_roles) if c]

    remap: dict[str, str] = {}
    unmapped_chromatic: list[str] = []
    for raw in sorted(set(source_colors)):
        norm = normalize_color(raw)
        if not norm:
            continue
        if norm in approved:
            remap[norm] = norm
            continue
        lab_s = hex_to_oklab(norm)
        chroma = math.hypot(lab_s[1], lab_s[2])
        if chroma < 0.045:
            L = lab_s[0]
            if L >= 0.96:
                remap[norm] = bg
            elif L >= 0.87:
                remap[norm] = surface
            elif L >= 0.71:
                remap[norm] = border
            elif L >= 0.49:
                remap[norm] = neutral
            elif L >= 0.28:
                remap[norm] = edge
            else:
                remap[norm] = text_primary
        else:
            unmapped_chromatic.append(norm)

    if not unmapped_chromatic:
        return remap
    pool = chromatic_pool or sorted(approved)
    if not pool:
        return remap

    pool_labs = [hex_to_oklab(p) for p in pool]
    src_labs = [hex_to_oklab(s) for s in unmapped_chromatic]
    k = len(pool)

    # 代价 = CIEDE2000 + 语义亮度层级惩罚（杜绝明暗反转与塌缩）
    def _pair_cost(s_hx: str, s_lab: tuple[float, float, float], p_hx: str, p_lab: tuple[float, float, float]) -> float:
        return delta_e_cie2000(s_hx, p_hx) + 38.0 * abs(s_lab[0] - p_lab[0])

    if len(unmapped_chromatic) == 1:
        s0 = unmapped_chromatic[0]
        best_j = min(range(k), key=lambda j: _pair_cost(s0, src_labs[0], pool[j], pool_labs[j]))
        remap[s0] = pool[best_j]
    elif len(unmapped_chromatic) <= k:
        cost_mat = [[_pair_cost(unmapped_chromatic[i], src_labs[i], pool[j], pool_labs[j]) for j in range(k)] for i in range(len(unmapped_chromatic))]
        # 若亮度跨度明显，附加明暗序位倒置惩罚，保持明暗层级
        s_ranks = sorted(range(len(unmapped_chromatic)), key=lambda i: src_labs[i][0])
        p_ranks = sorted(range(k), key=lambda j: pool_labs[j][0])
        s_pos = {idx: pos / max(1, len(s_ranks) - 1) for pos, idx in enumerate(s_ranks)}
        p_pos = {idx: pos / max(1, k - 1) for pos, idx in enumerate(p_ranks)}
        for i in range(len(unmapped_chromatic)):
            for j in range(k):
                cost_mat[i][j] += 10.0 * abs(s_pos[i] - p_pos[j])
        for r_i, c_j in hungarian_min_cost(cost_mat):
            remap[unmapped_chromatic[r_i]] = pool[c_j]
    else:
        # 杂色多于可用角色色：先 Oklab K-means++ 聚为 k 簇，簇中心用 Hungarian 1:1 匹配到色板角色（杜绝全塌缩）
        centers, labels, _ = oklab_kmeans_pp(src_labs, [1.0] * len(src_labs), k)
        center_hexes = [oklab_to_hex(*c) for c in centers]
        cost_mat = [[_pair_cost(center_hexes[i], centers[i], pool[j], pool_labs[j]) for j in range(len(pool))] for i in range(len(centers))]
        cluster_to_role = {r_i: pool[c_j] for r_i, c_j in hungarian_min_cost(cost_mat)}
        for i, s_hx in enumerate(unmapped_chromatic):
            remap[s_hx] = cluster_to_role.get(labels[i], pool[0])
    return remap


def compute_rules_sha256(style_cfg: dict[str, Any]) -> str:
    core = {k: style_cfg.get(k) for k in LOCKED_STYLE_KEYS}
    return canonical_hash(core)


def validate_style_core(style_cfg: dict[str, Any]) -> list[str]:
    """校验样式规范核心合法性与可读性底线。"""
    errors: list[str] = []
    palette = style_cfg.get("palette")
    if not isinstance(palette, dict) or not palette:
        errors.append("palette 必须为非空对象")
        palette = {}

    palette_name = str(style_cfg.get("palette_name", ""))
    if palette_name and is_rainbow_like_name(palette_name):
        errors.append(f"禁用彩虹色板: {palette_name}")

    for role, val in palette.items():
        if not isinstance(val, str) or normalize_color(val) is None:
            errors.append(f"palette.{role} 不是有效 hex/rgb 颜色: {val!r}")

    if "text_primary" in palette and "background" in palette:
        try:
            cr = contrast_ratio(palette["text_primary"], palette["background"])
            if cr < 4.5:
                errors.append(f"主文本与背景对比度不足 ({cr} < 4.5)")
        except ValueError:
            pass

    typo = style_cfg.get("typography", {})
    if not isinstance(typo, dict):
        errors.append("typography 必须为对象")
    else:
        if not str(typo.get("font_stack", "")).strip():
            errors.append("typography.font_stack 不能为空")
        min_fs = typo.get("min_font_size", 0)
        if not isinstance(min_fs, (int, float)) or min_fs < 7:
            errors.append(f"typography.min_font_size 过小或非法: {min_fs!r}")
        for k, sz in (typo.get("font_sizes") or {}).items():
            if not isinstance(sz, (int, float)) or sz < min_fs:
                errors.append(f"typography.font_sizes.{k}={sz} 小于 min_font_size={min_fs}")

    strokes = style_cfg.get("strokes", {})
    if not isinstance(strokes, dict) or not strokes:
        errors.append("strokes 必须为非空对象")
    else:
        for k, w in strokes.items():
            if not isinstance(w, (int, float)) or w <= 0:
                errors.append(f"strokes.{k} 必须为正数: {w!r}")

    canvas = style_cfg.get("canvas_rules", {})
    if isinstance(canvas, dict):
        if canvas.get("margin", 0) < 16:
            errors.append("canvas_rules.margin 不应小于 16")
        if canvas.get("grid_unit", 0) <= 0:
            errors.append("canvas_rules.grid_unit 必须大于 0")
    else:
        errors.append("canvas_rules 必须为对象")

    return errors


def infer_orientation(width: float | None, height: float | None) -> str:
    if not width or not height or width <= 0 or height <= 0:
        return "unknown"
    ratio = width / height
    if ratio > 1.08:
        return "landscape"
    if ratio < 0.92:
        return "portrait"
    return "square"


def inspect_png_header(path: Path) -> dict[str, Any]:
    """纯标准库解析 PNG IHDR 与 pHYs 元数据，不依赖 Pillow。"""
    data = path.read_bytes()
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"不是有效 PNG 文件: {path.name}")
    ihdr_len = struct.unpack(">I", data[8:12])[0]
    if data[12:16] != b"IHDR" or ihdr_len < 13:
        raise ValueError(f"PNG IHDR 块损坏: {path.name}")
    width, height, bit_depth, color_type = struct.unpack(">IIBB", data[16:26])
    dpi_x: float | None = None
    dpi_y: float | None = None

    pos = 8
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        ctype = data[pos + 4 : pos + 8]
        chunk_start = pos + 8
        chunk_end = chunk_start + length
        if chunk_end + 4 > len(data):
            break
        if ctype == b"pHYs" and length == 9:
            ppu_x, ppu_y, unit = struct.unpack(">IIB", data[chunk_start:chunk_end])
            if unit == 1:
                dpi_x = round(ppu_x * 0.0254, 1)
                dpi_y = round(ppu_y * 0.0254, 1)
            break
        if ctype == b"IEND":
            break
        pos = chunk_end + 4

    return {
        "format": "png",
        "width": width,
        "height": height,
        "bit_depth": bit_depth,
        "color_type": color_type,
        "dpi_x": dpi_x,
        "dpi_y": dpi_y,
        "orientation": infer_orientation(width, height),
        "aspect_ratio": round(width / height, 4) if height else None,
        "size_bytes": len(data),
    }


def _parse_style_attr(style_str: str | None) -> dict[str, str]:
    result: dict[str, str] = {}
    if not style_str:
        return result
    for part in style_str.split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            result[k.strip().lower()] = v.strip()
    return result


def _parse_float(val: str | None) -> float | None:
    if val is None:
        return None
    m = NUM_RE.search(str(val))
    return float(m.group(0)) if m else None


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[1] if "}" in tag else tag


def _has_svg_primitive(elem: ET.Element) -> bool:
    for sub in elem.iter():
        if _strip_ns(sub.tag) in SHAPE_TAGS:
            return True
    return False


def parse_svg_metrics(path: Path) -> dict[str, Any]:
    """解析 SVG 几何、配色、字体、描边、圆角、节点、连线、真实嵌入素材及文本标签。"""
    text, enc_meta = read_text_safe(path)
    root = ET.fromstring(text)

    width = _parse_float(root.attrib.get("width"))
    height = _parse_float(root.attrib.get("height"))
    vb_raw = root.attrib.get("viewBox") or root.attrib.get("viewbox")
    viewbox = None
    if vb_raw:
        nums = [float(x) for x in NUM_RE.findall(vb_raw)]
        if len(nums) == 4:
            viewbox = nums
            width = width or nums[2]
            height = height or nums[3]

    colors: set[str] = set()
    color_weights: dict[str, float] = {}
    font_families: set[str] = set()
    font_sizes: set[float] = set()
    font_size_values: list[float] = []
    stroke_widths: set[float] = set()
    stroke_width_counts: dict[str, int] = {}
    corner_radii: set[float] = set()
    marker_ids: list[str] = []
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    assets_used: dict[str, int] = {}
    embedded_assets: dict[str, dict[str, int]] = {}
    embedded_asset_areas: list[float] = []
    occupied_area = 0.0
    texts: list[str] = []
    shape_count = 0
    content_shape_count = 0
    canvas_area = max(1.0, float((width or 1.0) * (height or 1.0)))

    def _elem_area(tag_name: str, attrs: dict[str, str]) -> float:
        if tag_name == "rect":
            ew = _parse_float(attrs.get("width")) or 0.0
            eh = _parse_float(attrs.get("height")) or 0.0
            return max(0.0, ew * eh)
        if tag_name == "circle":
            er = _parse_float(attrs.get("r")) or 0.0
            return math.pi * er * er
        if tag_name == "ellipse":
            rx_e = _parse_float(attrs.get("rx")) or 0.0
            ry_e = _parse_float(attrs.get("ry")) or 0.0
            return math.pi * rx_e * ry_e
        if tag_name == "image":
            return max(0.0, (_parse_float(attrs.get("width")) or 0.0) * (_parse_float(attrs.get("height")) or 0.0))
        return 0.0

    def _walk(elem: ET.Element, inherited_asset_id: str, inside_non_content: bool) -> None:
        nonlocal shape_count, content_shape_count, occupied_area
        tag = _strip_ns(elem.tag)
        attrib = elem.attrib
        inline = _parse_style_attr(attrib.get("style"))
        is_non_content = (
            inside_non_content
            or attrib.get("data-forge-added") == "true"
            or bool(attrib.get("data-asset-embedded"))
            or tag in ("defs", "marker")
        )

        if tag in SHAPE_TAGS:
            shape_count += 1
            if not is_non_content:
                content_shape_count += 1
                ea = _elem_area(tag, attrib)
                if 0.0 < ea < canvas_area * 0.90:
                    occupied_area += ea
        if tag == "marker" and attrib.get("id"):
            marker_ids.append(attrib["id"])

        for attr_name in ("fill", "stroke", "stop-color"):
            cval = inline.get(attr_name) or attrib.get(attr_name)
            norm = normalize_color(cval)
            if norm:
                colors.add(norm)
                if tag not in ("defs", "marker"):
                    ea_w = _elem_area(tag, attrib) if attr_name == "fill" else 1.0
                    w_add = min(max(1.0, math.sqrt(max(1.0, ea_w)) * 0.15), 40.0)
                    color_weights[norm] = color_weights.get(norm, 0.0) + w_add

        ff = inline.get("font-family") or attrib.get("font-family")
        if ff:
            font_families.add(" ".join(ff.replace("'", "").replace('"', "").split()))

        fs = _parse_float(inline.get("font-size") or attrib.get("font-size"))
        if fs is not None:
            rfs = round(fs, 2)
            font_sizes.add(rfs)
            if tag == "text" and attrib.get("data-forge-added") != "true":
                font_size_values.append(rfs)

        sw = _parse_float(inline.get("stroke-width") or attrib.get("stroke-width"))
        if sw is not None and sw > 0:
            rsw = round(sw, 2)
            stroke_widths.add(rsw)
            if tag in SHAPE_TAGS and tag not in ("defs", "marker"):
                sk = f"{rsw:g}"
                stroke_width_counts[sk] = stroke_width_counts.get(sk, 0) + 1

        if tag == "rect":
            rx = _parse_float(attrib.get("rx"))
            if rx is not None and rx > 0:
                corner_radii.add(round(rx, 2))

        if tag == "text":
            joined = "".join(elem.itertext()).strip()
            if joined:
                texts.append(" ".join(joined.split()))

        elem_asset_id = attrib.get("data-asset-id", "")
        embed_kind = attrib.get("data-asset-embedded", "")
        if embed_kind and (elem_asset_id or inherited_asset_id):
            target_aid = elem_asset_id or inherited_asset_id
            bucket = embedded_assets.setdefault(target_aid, {"svg": 0, "raster_data_uri": 0, "fallback": 0, "empty": 0})
            if embed_kind == "svg":
                if _has_svg_primitive(elem):
                    bucket["svg"] += 1
                    dw = _parse_float(attrib.get("data-render-w"))
                    dh = _parse_float(attrib.get("data-render-h"))
                    if dw and dh:
                        embedded_asset_areas.append(round(dw * dh, 2))
                else:
                    bucket["empty"] += 1
            elif embed_kind == "raster_data_uri":
                href = attrib.get("href") or attrib.get("{http://www.w3.org/1999/xlink}href") or ""
                if href.startswith("data:image/"):
                    bucket["raster_data_uri"] += 1
                    ra = _elem_area("image", attrib)
                    if ra > 0:
                        embedded_asset_areas.append(round(ra, 2))
                else:
                    bucket["empty"] += 1
            elif embed_kind.startswith("fallback"):
                bucket["fallback"] += 1
            else:
                bucket["empty"] += 1

        node_id = attrib.get("data-node-id")
        next_asset_id = inherited_asset_id
        if node_id:
            if elem_asset_id:
                assets_used[elem_asset_id] = assets_used.get(elem_asset_id, 0) + 1
                next_asset_id = elem_asset_id
            nodes.append(
                {
                    "id": node_id,
                    "asset_id": elem_asset_id,
                    "label": attrib.get("data-label", ""),
                    "unit": attrib.get("data-unit", ""),
                }
            )
        elif elem_asset_id and not embed_kind and elem_asset_id != inherited_asset_id:
            assets_used[elem_asset_id] = assets_used.get(elem_asset_id, 0) + 1
            next_asset_id = elem_asset_id

        edge_id = attrib.get("data-edge-id")
        if edge_id:
            edges.append(
                {
                    "id": edge_id,
                    "from": attrib.get("data-from", ""),
                    "to": attrib.get("data-to", ""),
                    "label": attrib.get("data-label", ""),
                }
            )

        for child in elem:
            _walk(child, next_asset_id, is_non_content)

    _walk(root, "", False)

    declared_orient = root.attrib.get("data-orientation")
    orientation = declared_orient or infer_orientation(width, height)

    return {
        "format": "svg",
        "encoding": enc_meta["encoding"],
        "width": width,
        "height": height,
        "viewBox": viewbox,
        "orientation": orientation,
        "data_figure_id": root.attrib.get("data-figure-id"),
        "data_rules_sha256": root.attrib.get("data-rules-sha256"),
        "data_operation_mode": root.attrib.get("data-operation-mode"),
        "data_rewrite_mode": root.attrib.get("data-rewrite-mode"),
        "data_source_svg": root.attrib.get("data-source-svg"),
        "shape_count": shape_count,
        "content_shape_count": content_shape_count,
        "node_count": len(nodes),
        "edge_count": len(edges),
        "nodes": nodes,
        "edges": edges,
        "assets_used": assets_used,
        "embedded_assets": embedded_assets,
        "colors": sorted(colors),
        "color_distribution": {k: round(v / (sum(color_weights.values()) or 1.0), 4) for k, v in sorted(color_weights.items())},
        "font_families": sorted(font_families),
        "font_sizes": sorted(font_sizes),
        "font_size_values": font_size_values,
        "stroke_widths": sorted(stroke_widths),
        "stroke_width_counts": dict(sorted(stroke_width_counts.items())),
        "corner_radii": sorted(corner_radii),
        "marker_ids": sorted(set(marker_ids)),
        "whitespace_ratio": round(max(0.0, min(1.0, 1.0 - occupied_area / canvas_area)), 4),
        "embedded_asset_areas": embedded_asset_areas,
        "has_structured_ids": len(nodes) > 0 or len(edges) > 0,
        "texts": texts,
    }


def _default_for_hint(hint: Any) -> Any:
    if isinstance(hint, list):
        return []
    if isinstance(hint, dict):
        if hint.get("type") == "array":
            return []
        if hint.get("type") == "object":
            return {}
        if hint.get("type") == "boolean":
            return False
        if hint.get("type") in ("integer", "number"):
            return None
        if hint.get("type") == "string":
            return ""
        return {}
    if isinstance(hint, bool):
        return False
    if isinstance(hint, str):
        low = hint.lower()
        if low in ("list", "array", "paths"):
            return []
        if low in ("dict", "object", "map"):
            return {}
        if low in ("bool", "boolean"):
            return False
        return ""
    return None


def extract_output_contract_keys(case_data: dict[str, Any]) -> tuple[dict[str, Any], list[str], list[str]]:
    """解析 case.json 的 output_contract，返回 (默认骨架, 必填字段列表, 必填文件列表)。"""
    contract = case_data.get("output_contract")
    defaults: dict[str, Any] = {}
    required_fields: list[str] = []
    required_files: list[str] = []

    if isinstance(contract, list):
        for item in contract:
            if isinstance(item, str):
                defaults[item] = None
                required_fields.append(item)
    elif isinstance(contract, dict):
        meta_keys = {
            "required_fields",
            "required",
            "required_files",
            "files",
            "artifacts",
            "outputs",
            "fields",
            "properties",
            "description",
            "notes",
            "version",
        }
        for k, v in contract.items():
            if k in ("required_fields", "required") and isinstance(v, list):
                for name in v:
                    if isinstance(name, str):
                        required_fields.append(name)
                        defaults.setdefault(name, None)
            elif k == "required_files" and isinstance(v, list):
                for f in v:
                    if isinstance(f, str):
                        required_files.append(f)
                defaults[k] = list(required_files)
            elif k in ("files", "artifacts", "outputs") and isinstance(v, list):
                defaults[k] = list(v)
                required_fields.append(k)
                for f in v:
                    if isinstance(f, str) and ("/" in f or "." in Path(f).name):
                        required_files.append(f)
            elif k in ("fields", "properties") and isinstance(v, dict):
                for fname, fdesc in v.items():
                    required_fields.append(fname)
                    defaults.setdefault(fname, _default_for_hint(fdesc))
            elif k not in meta_keys:
                required_fields.append(k)
                defaults.setdefault(k, _default_for_hint(v))

    uniq_fields = list(dict.fromkeys(required_fields))
    uniq_files = list(dict.fromkeys(required_files))
    return defaults, uniq_fields, uniq_files


def infer_contract_paths(case_data: dict[str, Any]) -> dict[str, str]:
    """从 output_contract.required_files 推断自定义目录/文件路径（未指定时回退默认约定）。"""
    _, _, req_files = extract_output_contract_keys(case_data)
    paths = {
        "style_config": "style_config.json",
        "asset_mapping": "asset_mapping.json",
        "prompts_json": "prompts_pack.json",
        "prompts_md": "prompts_pack.md",
        "verification_report": "verification_report.json",
        "style_audit_json": "style_audit.json",
        "style_audit_md": "style_audit.md",
        "raster_audit": "raster_audit.json",
        "render_manifest": "render_manifest.json",
        "contact_sheet": "series_contact_sheet.png",
        "palette_swatch": "palette_swatch.png",
        "figures_dir": "figures",
    }
    fig_parents: list[str] = []
    for rf in req_files:
        norm = Path(rf).as_posix().lstrip("./")
        name_low = Path(norm).name.lower()
        if "style_config" in name_low and name_low.endswith(".json"):
            paths["style_config"] = norm
        elif "asset_mapping" in name_low and name_low.endswith(".json"):
            paths["asset_mapping"] = norm
        elif "prompt" in name_low and name_low.endswith(".json"):
            paths["prompts_json"] = norm
        elif "prompt" in name_low and name_low.endswith(".md"):
            paths["prompts_md"] = norm
        elif "verification" in name_low and name_low.endswith(".json"):
            paths["verification_report"] = norm
        elif "style_audit" in name_low and name_low.endswith(".json"):
            paths["style_audit_json"] = norm
        elif "style_audit" in name_low and name_low.endswith(".md"):
            paths["style_audit_md"] = norm
        elif "raster_audit" in name_low and name_low.endswith(".json"):
            paths["raster_audit"] = norm
        elif "render_manifest" in name_low and name_low.endswith(".json"):
            paths["render_manifest"] = norm
        elif "contact_sheet" in name_low and name_low.endswith(".png"):
            paths["contact_sheet"] = norm
        elif "palette_swatch" in name_low and name_low.endswith(".png"):
            paths["palette_swatch"] = norm
        elif name_low.endswith(".svg"):
            parent = Path(norm).parent.as_posix()
            if parent and parent != ".":
                fig_parents.append(parent)
    if fig_parents:
        # 取最常见的 SVG 输出目录
        paths["figures_dir"] = max(set(fig_parents), key=fig_parents.count)
    return paths


def init_result_contract(
    case_data: dict[str, Any],
    status: str = "partial",
    summary: str = "已完成输入探查，尚未完成最终生成与独立核验。",
    uncertainty: list[str] | None = None,
) -> dict[str, Any]:
    """初始化保留原 case_id 和全部 output_contract 键的诚实 result.json。"""
    case_id = case_data.get("case_id") or case_data.get("id") or "unknown-case"
    defaults, req_fields, req_files = extract_output_contract_keys(case_data)
    result: dict[str, Any] = dict(defaults)
    result.update(
        {
            "case_id": case_id,
            "status": status,
            "summary": summary,
            "generated_at": utc_now_iso(),
            "output_contract_fields": req_fields,
            "required_files": req_files,
            "figures": result.get("figures") if isinstance(result.get("figures"), list) else [],
            "generated_files": result.get("generated_files") if isinstance(result.get("generated_files"), list) else [],
            "uncertainty": list(uncertainty or []),
            "degradations": result.get("degradations") if isinstance(result.get("degradations"), list) else [],
            "sources": result.get("sources") if isinstance(result.get("sources"), list) else [],
        }
    )
    for k, val in defaults.items():
        if k not in result:
            result[k] = val
    return result


def detect_renderers() -> dict[str, Any]:
    """探测当前运行环境可用的渲染与像素采样后端。"""
    return {
        "python_pil": importlib.util.find_spec("PIL") is not None,
        "python_cairosvg": importlib.util.find_spec("cairosvg") is not None,
        "python_matplotlib": importlib.util.find_spec("matplotlib") is not None,
        "cli_rsvg_convert": shutil.which("rsvg-convert") is not None,
        "cli_inkscape": shutil.which("inkscape") is not None,
    }


def extract_palette_from_hex_map(palette: dict[str, str]) -> set[str]:
    out: set[str] = set()
    for val in palette.values():
        norm = normalize_color(val)
        if norm:
            out.add(norm)
    return out


def find_cjk_font_path() -> str | None:
    """探测系统可用中英文无衬线字体路径，避免 PIL/matplotlib 中文渲染成方框。"""
    candidates = [
        # Windows
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/msyhbd.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "C:/Windows/Fonts/simsun.ttc",
        "C:/Windows/Fonts/Deng.ttf",
        # Linux
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
        # macOS
        "/System/Library/Fonts/PingFang.ttc",
        "/Library/Fonts/Arial Unicode.ttf",
        # Fallback Latin
        "C:/Windows/Fonts/arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for p in candidates:
        if Path(p).is_file():
            return p
    return None
