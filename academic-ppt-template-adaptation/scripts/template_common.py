"""学术 PPT 模板与格式适配公共工具库（纯 Python 3 标准库，可选增强依赖）。"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import posixpath
import re
import shutil
import struct
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from xml.sax.saxutils import escape as _sax_escape

# OOXML 单位换算
EMU_PER_INCH = 914400
EMU_PER_PT = 12700
EMU_PER_CM = 360000

# 核心命名空间
NS = {
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
    "ct": "http://schemas.openxmlformats.org/package/2006/content-types",
    "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
}

REL_TYPE_SLIDE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide"
REL_TYPE_LAYOUT = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout"
REL_TYPE_MASTER = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster"
REL_TYPE_THEME = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme"
REL_TYPE_IMAGE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
REL_TYPE_NOTES = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide"
REL_TYPE_NOTES_MASTER = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster"

# 常见残余占位符模板词（用于拦截未替换内容）
BOILERPLATE_PATTERNS = [
    re.compile(r"^\s*click to add (title|text|subtitle|notes)\s*$", re.I),
    re.compile(r"click to add (title|text|subtitle)", re.I),
    re.compile(r"单击此处添加(标题|文本|副标题|备注)"),
    re.compile(r"点击此处添加(标题|文本|副标题|备注)"),
    re.compile(r"\blorem ipsum\b", re.I),
    re.compile(r"^\s*\[?\s*(insert|placeholder|todo|tbd)\b.{0,40}\]?\s*$", re.I),
]

# 图号与正文引用识别（支持英文 Fig./Figs./Figure/Table 与中文 图/表，兼容“如图1/见表2”）
FIG_DECL_RE = re.compile(
    r"(?:(?<![A-Za-z0-9_])(Figs?\.?|Figures?|Tables?)\s*(\d+)|(图|表)\s*(\d+))(?![\d.])",
    re.I,
)
FIG_REF_RANGE_RE = re.compile(
    r"(Figs?\.?|Figures?|图|Tables?|表)\s*(\d+)\s*[-–—~至到]\s*(\d+)",
    re.I,
)

# 字体自动探测优先序（先匹配已安装，消除 Linux LibreOffice 中文方块乱码）
PREFERRED_EA_FONTS = (
    "Noto Sans CJK SC",
    "WenQuanYi Zen Hei",
    "Source Han Sans SC",
    "Microsoft YaHei",
    "SimHei",
    "DengXian",
    "SimSun",
    "PingFang SC",
)
PREFERRED_LATIN_FONTS = (
    "Calibri",
    "Liberation Sans",
    "DejaVu Sans",
    "Arial",
    "Helvetica",
)

# 常见字体族名到系统字体文件名的映射提示
FONT_TOKEN_HINTS = {
    "calibri": ["calibri"],
    "arial": ["arial", "liberation sans", "liberationsans"],
    "times new roman": ["times", "liberation serif", "liberationserif"],
    "helvetica": ["helvetica", "arial", "nimbus sans"],
    "georgia": ["georgia"],
    "consolas": ["consolas", "consola"],
    "microsoft yahei": ["msyh", "microsoft yahei", "yahei"],
    "microsoft jhenghei": ["msjh", "microsoft jhenghei"],
    "simhei": ["simhei", "heiti"],
    "simsun": ["simsun", "nsimsun", "songti"],
    "dengxian": ["deng", "dengxian"],
    "noto sans cjk sc": ["notosanscjksc", "notosanscjk", "noto sans cjk", "sourcehansans"],
    "noto sans cjk": ["notosanscjk", "noto sans cjk"],
    "source han sans sc": ["sourcehansanssc", "sourcehansans", "source han sans", "notosanscjk"],
    "source han sans": ["sourcehansans", "source han sans", "notosanscjk"],
    "wenquanyi zen hei": ["wenquanyi", "wqyzenhei", "wqy-zenhei", "wqy-microhei"],
    "dejavu sans": ["dejavusans", "dejavu sans"],
    "liberation sans": ["liberationsans", "liberation sans"],
}

_ILLEGAL_XML_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def xml_escape(text: str, is_attr: bool = False) -> str:
    """安全转义 XML 文本，剔除非法控制字符。"""
    cleaned = _ILLEGAL_XML_RE.sub("", str(text or ""))
    if is_attr:
        return _sax_escape(cleaned, {'"': "&quot;", "'": "&apos;"})
    return _sax_escape(cleaned)


def sha256_bytes(data: bytes) -> str:
    """计算字节串 SHA-256。"""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path | str) -> str:
    """计算文件 SHA-256（流式读取）。"""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def read_text_safe(path: Path | str) -> Tuple[str, str]:
    """安全探测文本编码并读取（UTF-8-SIG/UTF-8/UTF-16/GB18030）。"""
    raw = Path(path).read_bytes()
    for enc in ("utf-8-sig", "utf-8", "utf-16", "gb18030"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8-replace"


def read_json(path: Path | str) -> Any:
    """读取 JSON 文件（自动兼容 BOM/常见编码）。"""
    text, _ = read_text_safe(path)
    return json.loads(text)


def write_json(path: Path | str, data: Any) -> Path:
    """以 UTF-8 无 BOM 格式写出 JSON（自动建目录）。"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return p


def discover_installed_fonts() -> Tuple[str, List[str]]:
    """探测本机已安装字体（优先 fc-list，回退系统字体目录，不泄露用户目录）。"""
    fc_bin = shutil.which("fc-list")
    if fc_bin:
        try:
            proc = subprocess.run(
                [fc_bin, ":", "family"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                fams = sorted(
                    {
                        part.strip().lower()
                        for line in proc.stdout.splitlines()
                        for part in line.split(",")
                        if part.strip()
                    }
                )
                return "fc-list", fams
        except (OSError, subprocess.SubprocessError):
            pass

    font_dirs: List[Path] = []
    if sys.platform.startswith("win"):
        windir = os.environ.get("WINDIR") or os.environ.get("SystemRoot")
        if windir:
            font_dirs.append(Path(windir) / "Fonts")
    else:
        font_dirs.extend([Path("/usr/share/fonts"), Path("/usr/local/share/fonts")])

    tokens: set[str] = set()
    for d in font_dirs:
        if d.is_dir():
            try:
                for p in d.rglob("*"):
                    if p.suffix.lower() in {".ttf", ".otf", ".ttc", ".otc"}:
                        tokens.add(p.stem.lower())
            except OSError:
                continue
    if tokens:
        return "system_fonts_dir", sorted(tokens)
    return "unavailable", []


def check_font_availability(family: str, method: str, installed_tokens: Sequence[str]) -> Dict[str, Any]:
    """评估指定字体在本机/容器环境中的可用性与回退风险。"""
    fam = (family or "").strip()
    if not fam:
        return {
            "family": "",
            "available": False,
            "match_method": method,
            "fallback_risk": "unknown",
            "note": "模板未声明该字体槽位",
        }
    if method == "unavailable":
        return {
            "family": fam,
            "available": None,
            "match_method": "unavailable",
            "fallback_risk": "medium",
            "note": "环境无 fc-list 且无法枚举系统字体目录，导出时需复核替换情况",
        }
    low = fam.lower()
    compact = re.sub(r"[\s_-]+", "", low)
    hints = FONT_TOKEN_HINTS.get(low, [low, compact])
    # 精确匹配优先；避免 "sans" 等泛词误判
    matched = None
    for tok in installed_tokens:
        tlow = tok.lower()
        tcompact = re.sub(r"[\s_-]+", "", tlow)
        if tlow == low or tcompact == compact:
            matched = tok
            break
        for h in hints:
            hc = re.sub(r"[\s_-]+", "", h.lower())
            if len(hc) >= 4 and (tlow == h.lower() or tcompact.startswith(hc) or hc in tlow):
                matched = tok
                break
        if matched:
            break

    is_cjk = any(k in low for k in ("yahei", "jhenghei", "simhei", "simsun", "deng", "cjk", "han", "song", "hei", "kaiti", "fangsong", "pingfang", "wenquanyi"))
    if matched:
        risk = "low" if (low in matched.lower() or compact in re.sub(r"[\s_-]+", "", matched.lower())) else "medium"
        return {
            "family": fam,
            "available": True,
            "match_method": method,
            "matched_token": matched,
            "fallback_risk": risk,
            "is_cjk": is_cjk,
            "suggested_fallback": fam if risk == "low" else ("Noto Sans CJK SC" if is_cjk else "Liberation Sans"),
        }
    return {
        "family": fam,
        "available": False,
        "match_method": method,
        "matched_token": None,
        "fallback_risk": "high",
        "is_cjk": is_cjk,
        "suggested_fallback": "Noto Sans CJK SC" if is_cjk else "Liberation Sans / DejaVu Sans",
    }


def _pick_first_installed(candidates: Sequence[str], method: str, installed_tokens: Sequence[str], default: str) -> Tuple[str, bool]:
    """从候选字体列表中选出本机首个真实已安装字体；无探测能力时返回 default。"""
    if method == "unavailable":
        return default, False
    for fam in candidates:
        res = check_font_availability(fam, method, installed_tokens)
        if res.get("available") is True:
            return fam, True
    return default, False


def select_font_pair(
    theme_fonts: Dict[str, Dict[str, str]],
    method: Optional[str] = None,
    installed_tokens: Optional[Sequence[str]] = None,
    substitute_missing: bool = True,
) -> Dict[str, Any]:
    """确定 major/minor 的拉丁与东亚双字体，消除空 ea 或缺失字体导致的方块乱码。"""
    if method is None or installed_tokens is None:
        method, installed_tokens = discover_installed_fonts()

    inst_latin, has_inst_latin = _pick_first_installed(PREFERRED_LATIN_FONTS, method, installed_tokens, "Calibri")
    inst_ea, has_inst_ea = _pick_first_installed(PREFERRED_EA_FONTS, method, installed_tokens, "Noto Sans CJK SC")

    out: Dict[str, str] = {}
    substitutions: List[Dict[str, str]] = []
    for grp in ("major", "minor"):
        raw_latin = (theme_fonts.get(grp, {}).get("latin") or "").strip()
        raw_ea = (theme_fonts.get(grp, {}).get("ea") or "").strip()

        # Latin 槽位
        if not raw_latin:
            chosen_latin = inst_latin
            substitutions.append({"slot": f"{grp}.latin", "from": "(empty)", "to": chosen_latin, "reason": "template_empty"})
        else:
            fa = check_font_availability(raw_latin, method, installed_tokens)
            if substitute_missing and fa.get("available") is False and has_inst_latin:
                chosen_latin = inst_latin
                substitutions.append({"slot": f"{grp}.latin", "from": raw_latin, "to": chosen_latin, "reason": "missing_on_host"})
            else:
                chosen_latin = raw_latin

        # East Asian 槽位：绝不回退成纯拉丁字体（如 Calibri）
        if not raw_ea:
            chosen_ea = inst_ea
            substitutions.append({"slot": f"{grp}.ea", "from": "(empty)", "to": chosen_ea, "reason": "template_empty"})
        else:
            fa_ea = check_font_availability(raw_ea, method, installed_tokens)
            if substitute_missing and fa_ea.get("available") is False and has_inst_ea:
                chosen_ea = inst_ea
                substitutions.append({"slot": f"{grp}.ea", "from": raw_ea, "to": chosen_ea, "reason": "missing_on_host"})
            else:
                chosen_ea = raw_ea

        out[f"{grp}_latin"] = chosen_latin
        out[f"{grp}_ea"] = chosen_ea

    return {
        "fonts": out,
        "substitutions": substitutions,
        "installed_latin_fallback": inst_latin if has_inst_latin else None,
        "installed_ea_fallback": inst_ea if has_inst_ea else None,
        "font_discovery_method": method,
    }


def contains_cjk(text: str) -> bool:
    """判断文本是否包含中日韩字符。"""
    return any(_is_cjk_char(ch) for ch in (text or ""))


def extract_text_from_pdf(pdf_path: Path | str) -> Tuple[List[Dict[str, Any]], str, Optional[str]]:
    """按 pypdf -> pymupdf -> pdftotext 顺序提取 PDF 逐页文本，不编造缺失内容。"""
    p = Path(pdf_path)
    if importlib.util.find_spec("pypdf") is not None:
        try:
            from pypdf import PdfReader  # type: ignore

            reader = PdfReader(str(p))
            pages = [{"page": i, "text": (pg.extract_text() or "").strip()} for i, pg in enumerate(reader.pages, start=1)]
            return pages, "pypdf", None
        except Exception as exc:
            err_pypdf = f"pypdf 读取失败: {exc}"
    else:
        err_pypdf = ""

    if importlib.util.find_spec("fitz") is not None:
        try:
            import fitz  # type: ignore

            doc = fitz.open(str(p))
            try:
                pages = [{"page": i, "text": pg.get_text("text").strip()} for i, pg in enumerate(doc, start=1)]
            finally:
                doc.close()
            return pages, "pymupdf", None
        except Exception as exc:
            err_pypdf = f"{err_pypdf}; pymupdf 读取失败: {exc}".strip("; ")

    pdftotext_bin = shutil.which("pdftotext")
    if pdftotext_bin:
        try:
            proc = subprocess.run([pdftotext_bin, "-layout", str(p), "-"], capture_output=True, text=True, timeout=60, check=False)
            if proc.returncode == 0:
                chunks = proc.stdout.split("\x0c")
                pages = [{"page": i, "text": ch.strip()} for i, ch in enumerate(chunks, start=1) if ch.strip()]
                return pages, "pdftotext", None
        except (OSError, subprocess.SubprocessError) as exc:
            err_pypdf = f"{err_pypdf}; pdftotext 失败: {exc}".strip("; ")

    msg = "环境缺少 pypdf/pymupdf/pdftotext 或 PDF 无法解析，未能自动提取 PDF 正文"
    if err_pypdf:
        msg = f"{msg}（{err_pypdf}）"
    return [], "unavailable", msg


def probe_environment() -> Dict[str, Any]:
    """探测 Python 扩展库、渲染工具及字体发现能力。"""
    mods = {
        "python_pptx": importlib.util.find_spec("pptx") is not None,
        "pil": importlib.util.find_spec("PIL") is not None,
        "pypdf": importlib.util.find_spec("pypdf") is not None,
        "pymupdf": importlib.util.find_spec("fitz") is not None,
    }
    bins = {
        "libreoffice": shutil.which("libreoffice") is not None,
        "soffice": shutil.which("soffice") is not None,
        "pdftoppm": shutil.which("pdftoppm") is not None,
        "pdftotext": shutil.which("pdftotext") is not None,
        "pdffonts": shutil.which("pdffonts") is not None,
        "fc_list": shutil.which("fc-list") is not None,
    }
    font_method, font_tokens = discover_installed_fonts()
    return {
        "python_version": sys.version.split()[0],
        "modules": mods,
        "binaries": bins,
        "font_discovery_method": font_method,
        "font_count": len(font_tokens),
        "recommended_engine": "python-pptx" if mods["python_pptx"] else "openxml",
        "can_render_pdf_png": (bins["libreoffice"] or bins["soffice"]) and bins["pdftoppm"],
    }


def init_result_skeleton(
    case_json_path: Optional[Path | str],
    out_path: Path | str,
    skill_name: str = "academic-ppt-template-adaptation",
    status: str = "partial",
    overwrite: bool = False,
) -> Dict[str, Any]:
    """尽早落盘诚实 partial result.json，完整保留原始 case_id 与 output_contract 键。"""
    out_p = Path(out_path)
    if out_p.exists() and not overwrite:
        try:
            existing = read_json(out_p)
            if isinstance(existing, dict) and existing.get("status") in {"completed", "ok", "success"}:
                return existing
        except Exception:
            pass

    payload: Dict[str, Any] = {
        "case_id": None,
        "status": status,
        "skill": skill_name,
        "uncertainty": ["任务尚处于初始化/部分完成阶段，待全册套模、渲染核验与终检完成后更新。"],
        "sources": [],
        "change_records": [],
    }
    if case_json_path and Path(case_json_path).is_file():
        case_data = read_json(case_json_path)
        if isinstance(case_data, dict):
            if "case_id" in case_data:
                payload["case_id"] = case_data["case_id"]
            contract = case_data.get("output_contract")
            if isinstance(contract, dict):
                for k, v in contract.items():
                    if k not in payload:
                        payload[k] = None if not isinstance(v, (list, dict)) else ([] if isinstance(v, list) else {})
            elif isinstance(contract, list):
                for k in contract:
                    if isinstance(k, str) and k not in payload:
                        payload[k] = None
            payload["output_contract_keys"] = (
                list(contract.keys()) if isinstance(contract, dict) else (list(contract) if isinstance(contract, list) else [])
            )
            payload["sources"].append(str(Path(case_json_path).name))
    write_json(out_p, payload)
    return payload


def update_result_json(
    out_path: Path | str,
    updates: Dict[str, Any],
    case_json_path: Optional[Path | str] = None,
) -> Dict[str, Any]:
    """增量更新 result.json，始终保留原有 case_id 与 output_contract 键。"""
    out_p = Path(out_path)
    if out_p.is_file():
        data = read_json(out_p)
        if not isinstance(data, dict):
            data = {}
    else:
        data = init_result_skeleton(case_json_path, out_p, overwrite=True)

    # 确保 contract 键不丢失
    if case_json_path and Path(case_json_path).is_file():
        case_data = read_json(case_json_path)
        if isinstance(case_data, dict):
            if case_data.get("case_id") is not None:
                data["case_id"] = case_data["case_id"]
            contract = case_data.get("output_contract")
            keys = contract.keys() if isinstance(contract, dict) else (contract if isinstance(contract, list) else [])
            for k in keys:
                if isinstance(k, str) and k not in data:
                    data[k] = None

    for k, v in updates.items():
        data[k] = v
    write_json(out_p, data)
    return data


# -------------------- OpenXML 路径与解析辅助 --------------------

def resolve_pptx_path(base_part: str, target: str) -> str:
    """将 .rels 中相对/绝对目标规范化为 ZIP 内部 POSIX 路径（无前导斜杠）。"""
    t = (target or "").replace("\\", "/")
    if t.startswith("/"):
        return posixpath.normpath(t.lstrip("/"))
    base_dir = posixpath.dirname(base_part.replace("\\", "/").lstrip("/"))
    return posixpath.normpath(posixpath.join(base_dir, t)).lstrip("/")


def rels_path_for(part_path: str) -> str:
    """返回指定 part 对应的 _rels/*.rels 路径。"""
    norm = part_path.replace("\\", "/").lstrip("/")
    d, name = posixpath.split(norm)
    return posixpath.join(d, "_rels", f"{name}.rels") if d else f"_rels/{name}.rels"


def read_xml_part(zf: zipfile.ZipFile, part_path: str) -> Optional[ET.Element]:
    """从 ZIP 读取并解析 XML part；不存在时返回 None。"""
    norm = part_path.replace("\\", "/").lstrip("/")
    if norm not in zf.namelist():
        return None
    return ET.fromstring(zf.read(norm))


def parse_rels(zf: zipfile.ZipFile, part_path: str) -> List[Dict[str, Any]]:
    """解析某 part 的 .rels 文件。"""
    rp = rels_path_for(part_path)
    root = read_xml_part(zf, rp)
    if root is None:
        return []
    out: List[Dict[str, Any]] = []
    for elem in root.findall(f"{{{NS['rel']}}}Relationship"):
        mode = elem.attrib.get("TargetMode", "")
        target = elem.attrib.get("Target", "")
        external = mode.lower() == "external"
        resolved = target if external else resolve_pptx_path(part_path, target)
        out.append(
            {
                "id": elem.attrib.get("Id", ""),
                "type": elem.attrib.get("Type", ""),
                "target": target,
                "resolved": resolved,
                "external": external,
            }
        )
    return out


def list_slides_in_order(zf: zipfile.ZipFile) -> List[Dict[str, Any]]:
    """按 presentation.xml p:sldIdLst 顺序返回所有幻灯片条目。"""
    pres = read_xml_part(zf, "ppt/presentation.xml")
    if pres is None:
        return []
    rels = {r["id"]: r for r in parse_rels(zf, "ppt/presentation.xml")}
    sld_lst = pres.find(f"{{{NS['p']}}}sldIdLst")
    if sld_lst is None:
        return []
    slides: List[Dict[str, Any]] = []
    for idx, sld in enumerate(sld_lst.findall(f"{{{NS['p']}}}sldId"), start=1):
        rid = sld.attrib.get(f"{{{NS['r']}}}id", "")
        rel_info = rels.get(rid, {})
        slides.append(
            {
                "index": idx,
                "id": sld.attrib.get("id", ""),
                "rid": rid,
                "part": rel_info.get("resolved", ""),
                "exists": rel_info.get("resolved", "") in zf.namelist(),
            }
        )
    return slides


def template_parts_hashes(pptx_path: Path | str) -> Dict[str, str]:
    """计算 pptx 内部所有 slideMasters/slideLayouts/theme 的原始字节 SHA-256。"""
    hashes: Dict[str, str] = {}
    with zipfile.ZipFile(pptx_path, "r") as zf:
        for name in sorted(zf.namelist()):
            if (
                (name.startswith("ppt/slideMasters/") or name.startswith("ppt/slideLayouts/") or name.startswith("ppt/theme/"))
                and name.endswith(".xml")
                and "/_rels/" not in name
            ):
                hashes[name] = sha256_bytes(zf.read(name))
    return hashes


# -------------------- 颜色解析与 WCAG 对比度 --------------------

def hex_normalize(val: Optional[str]) -> Optional[str]:
    """规范化为 #RRGGBB 大写格式。"""
    if not val:
        return None
    s = val.strip().lstrip("#").upper()
    if re.fullmatch(r"[0-9A-F]{6}", s):
        return f"#{s}"
    return None


def _hex_to_rgb(hex_rgb: str) -> Tuple[int, int, int]:
    s = hex_rgb.lstrip("#")
    return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)


def _rgb_to_hex(r: float, g: float, b: float) -> str:
    clamp = lambda x: max(0, min(255, int(round(x))))
    return f"#{clamp(r):02X}{clamp(g):02X}{clamp(b):02X}"


def _rgb_to_hsl(r: float, g: float, b: float) -> Tuple[float, float, float]:
    rn, gn, bn = r / 255.0, g / 255.0, b / 255.0
    mx, mn = max(rn, gn, bn), min(rn, gn, bn)
    l = (mx + mn) / 2.0
    if mx == mn:
        return 0.0, 0.0, l
    d = mx - mn
    s = d / (2.0 - mx - mn) if l > 0.5 else d / (mx + mn)
    if mx == rn:
        h = (gn - bn) / d + (6.0 if gn < bn else 0.0)
    elif mx == gn:
        h = (bn - rn) / d + 2.0
    else:
        h = (rn - gn) / d + 4.0
    return h / 6.0, s, l


def _hsl_to_rgb(h: float, s: float, l: float) -> Tuple[float, float, float]:
    if s == 0.0:
        v = l * 255.0
        return v, v, v
    def _hue(p: float, q: float, t: float) -> float:
        if t < 0.0:
            t += 1.0
        if t > 1.0:
            t -= 1.0
        if t < 1.0 / 6.0:
            return p + (q - p) * 6.0 * t
        if t < 0.5:
            return q
        if t < 2.0 / 3.0:
            return p + (q - p) * (2.0 / 3.0 - t) * 6.0
        return p
    q = l * (1.0 + s) if l < 0.5 else l + s - l * s
    p = 2.0 * l - q
    return _hue(p, q, h + 1.0 / 3.0) * 255.0, _hue(p, q, h) * 255.0, _hue(p, q, h - 1.0 / 3.0) * 255.0


def apply_color_transforms(hex_rgb: str, color_elem: ET.Element) -> str:
    """应用 DrawingML 常见亮度/色调修饰子元素（tint/shade 按 sRGB，lumMod/lumOff 按 HSL）。"""
    r, g, b = (float(c) for c in _hex_to_rgb(hex_rgb))
    for child in color_elem:
        tag = child.tag.split("}")[-1]
        raw_val = child.attrib.get("val")
        if raw_val is None:
            continue
        try:
            v = float(raw_val) / 100000.0
        except ValueError:
            continue
        if tag == "tint":
            r = r + (255.0 - r) * (1.0 - v)
            g = g + (255.0 - g) * (1.0 - v)
            b = b + (255.0 - b) * (1.0 - v)
        elif tag == "shade":
            r *= v
            g *= v
            b *= v
        elif tag in ("lumMod", "lumOff"):
            h, s, l = _rgb_to_hsl(max(0.0, min(255.0, r)), max(0.0, min(255.0, g)), max(0.0, min(255.0, b)))
            l = l * v if tag == "lumMod" else l + v
            l = max(0.0, min(1.0, l))
            r, g, b = _hsl_to_rgb(h, s, l)
    return _rgb_to_hex(r, g, b)


def relative_luminance(hex_rgb: str) -> float:
    """按 WCAG 2.1 计算相对亮度。"""
    r, g, b = _hex_to_rgb(hex_rgb)

    def _lin(c: int) -> float:
        s = c / 255.0
        return s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def wcag_contrast(fg_hex: str, bg_hex: str) -> float:
    """计算前景色与背景色的 WCAG 对比度（1.0–21.0）。"""
    l1 = relative_luminance(fg_hex)
    l2 = relative_luminance(bg_hex)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def wcag_pass(ratio: float, font_pt: float = 14.0, bold: bool = False) -> Tuple[bool, float, bool]:
    """判定 WCAG AA 对比度是否达标（正文 >=4.5:1，大字 >=18pt 或 >=14pt 粗体 >=3.0:1）。"""
    is_large = font_pt >= 18.0 or (bold and font_pt >= 14.0)
    threshold = 3.0 if is_large else 4.5
    return ratio >= threshold, threshold, is_large


DEFAULT_CLR_MAP = {
    "bg1": "lt1",
    "tx1": "dk1",
    "bg2": "lt2",
    "tx2": "dk2",
    "accent1": "accent1",
    "accent2": "accent2",
    "accent3": "accent3",
    "accent4": "accent4",
    "accent5": "accent5",
    "accent6": "accent6",
    "hlink": "hlink",
    "folHlink": "folHlink",
}


def parse_clr_map(master_root: Optional[ET.Element]) -> Dict[str, str]:
    """解析 slideMaster 上的 p:clrMap 颜色槽位映射。"""
    cmap = dict(DEFAULT_CLR_MAP)
    if master_root is not None:
        node = master_root.find(f"{{{NS['p']}}}clrMap")
        if node is not None:
            for k in list(DEFAULT_CLR_MAP.keys()):
                if k in node.attrib:
                    cmap[k] = node.attrib[k]
    return cmap


def apply_clr_map_override(root: Optional[ET.Element], base_map: Dict[str, str]) -> Dict[str, str]:
    """应用 slide/layout 级 p:clrMapOvr/a:overrideClrMapping 覆盖映射。"""
    cmap = dict(base_map)
    if root is None:
        return cmap
    ovr = root.find(f"{{{NS['p']}}}clrMapOvr/{{{NS['a']}}}overrideClrMapping")
    if ovr is not None:
        for k in list(DEFAULT_CLR_MAP.keys()):
            if k in ovr.attrib:
                cmap[k] = ovr.attrib[k]
    return cmap


def _extract_color_node(container: Optional[ET.Element]) -> Optional[ET.Element]:
    if container is None:
        return None
    for tag in ("srgbClr", "schemeClr", "sysClr", "prstClr"):
        node = container.find(f"{{{NS['a']}}}{tag}")
        if node is not None:
            return node
    return None


def resolve_color_elem(
    color_elem: Optional[ET.Element],
    theme_colors: Dict[str, str],
    clr_map: Optional[Dict[str, str]] = None,
) -> Optional[str]:
    """将 DrawingML 颜色元素解析为 #RRGGBB。"""
    if color_elem is None:
        return None
    cmap = clr_map or DEFAULT_CLR_MAP
    tag = color_elem.tag.split("}")[-1]
    base: Optional[str] = None
    if tag == "srgbClr":
        base = hex_normalize(color_elem.attrib.get("val"))
    elif tag == "sysClr":
        base = hex_normalize(color_elem.attrib.get("lastClr") or color_elem.attrib.get("val"))
    elif tag == "schemeClr":
        slot = color_elem.attrib.get("val", "")
        mapped = cmap.get(slot, slot)
        base = hex_normalize(theme_colors.get(mapped) or theme_colors.get(slot))
    elif tag == "prstClr":
        presets = {"black": "#000000", "white": "#FFFFFF", "red": "#FF0000", "blue": "#0000FF", "gray": "#808080"}
        base = presets.get(color_elem.attrib.get("val", "").lower())
    if not base:
        return None
    return apply_color_transforms(base, color_elem)


def pick_high_contrast_scheme_color(
    bg_hex: str,
    theme_colors: Dict[str, str],
    clr_map: Dict[str, str],
    candidates: Sequence[str] = ("tx1", "dk2", "lt1", "accent1", "tx2"),
    min_ratio: float = 4.5,
) -> Tuple[str, str, float]:
    """从主题色槽位中挑选满足对比度的最高可读性颜色。"""
    best = (candidates[0], "#1E293B", 0.0)
    for slot in candidates:
        mapped = clr_map.get(slot, slot)
        hex_val = hex_normalize(theme_colors.get(mapped) or theme_colors.get(slot))
        if not hex_val:
            continue
        ratio = wcag_contrast(hex_val, bg_hex)
        if ratio >= min_ratio:
            return slot, hex_val, ratio
        if ratio > best[2]:
            best = (slot, hex_val, ratio)
    return best


def parse_theme_info(zf: zipfile.ZipFile, theme_part: str) -> Dict[str, Any]:
    """解析 ppt/theme/themeN.xml 的主色板与拉丁/东亚字体方案。"""
    root = read_xml_part(zf, theme_part)
    if root is None:
        return {"part": theme_part, "name": "", "colors": {}, "fonts": {"major": {}, "minor": {}}}
    a = NS["a"]
    colors: Dict[str, str] = {}
    clr_scheme = root.find(f".//{{{a}}}clrScheme")
    clr_scheme_name = clr_scheme.attrib.get("name", "") if clr_scheme is not None else ""
    if clr_scheme is not None:
        for child in clr_scheme:
            slot = child.tag.split("}")[-1]
            cnode = _extract_color_node(child)
            if cnode is not None:
                hx = resolve_color_elem(cnode, {}, {})
                if hx:
                    colors[slot] = hx

    fonts: Dict[str, Dict[str, str]] = {"major": {}, "minor": {}}
    font_scheme = root.find(f".//{{{a}}}fontScheme")
    font_scheme_name = font_scheme.attrib.get("name", "") if font_scheme is not None else ""
    if font_scheme is not None:
        for key, tag in (("major", "majorFont"), ("minor", "minorFont")):
            node = font_scheme.find(f"{{{a}}}{tag}")
            if node is not None:
                for script in ("latin", "ea", "cs"):
                    sn = node.find(f"{{{a}}}{script}")
                    fonts[key][script] = sn.attrib.get("typeface", "") if sn is not None else ""
    return {
        "part": theme_part,
        "name": root.attrib.get("name", ""),
        "color_scheme_name": clr_scheme_name,
        "font_scheme_name": font_scheme_name,
        "colors": colors,
        "fonts": fonts,
    }


def extract_bg_hex(root: Optional[ET.Element], theme_colors: Dict[str, str], clr_map: Dict[str, str]) -> Optional[str]:
    """解析 slide/layout/master 背景纯色（solidFill）。"""
    if root is None:
        return None
    a, p = NS["a"], NS["p"]
    bg_pr = root.find(f"./{{{p}}}cSld/{{{p}}}bg/{{{p}}}bgPr")
    if bg_pr is not None:
        solid = bg_pr.find(f"{{{a}}}solidFill")
        if solid is not None:
            return resolve_color_elem(_extract_color_node(solid), theme_colors, clr_map)
        grad = bg_pr.find(f"{{{a}}}gradFill")
        if grad is not None:
            gs = grad.find(f".//{{{a}}}gs")
            if gs is not None:
                return resolve_color_elem(_extract_color_node(gs), theme_colors, clr_map)
    bg_ref = root.find(f"./{{{p}}}cSld/{{{p}}}bg/{{{p}}}bgRef")
    if bg_ref is not None:
        return resolve_color_elem(_extract_color_node(bg_ref), theme_colors, clr_map)
    return None


def parse_master_tx_styles(
    master_root: Optional[ET.Element],
    theme_colors: Dict[str, str],
    clr_map: Dict[str, str],
) -> Dict[str, Dict[str, Any]]:
    """提取 slideMaster txStyles（title/body/other）默认字号与颜色。"""
    result: Dict[str, Dict[str, Any]] = {}
    if master_root is None:
        return result
    a, p = NS["a"], NS["p"]
    tx = master_root.find(f"{{{p}}}txStyles")
    if tx is None:
        return result
    for key, tag in (("title", "titleStyle"), ("body", "bodyStyle"), ("other", "otherStyle")):
        node = tx.find(f"{{{p}}}{tag}")
        if node is None:
            continue
        lvl1 = node.find(f"{{{a}}}lvl1pPr")
        def_rpr = lvl1.find(f"{{{a}}}defRPr") if lvl1 is not None else None
        sz = None
        color = None
        if def_rpr is not None:
            if "sz" in def_rpr.attrib:
                try:
                    sz = float(def_rpr.attrib["sz"]) / 100.0
                except ValueError:
                    pass
            solid = def_rpr.find(f"{{{a}}}solidFill")
            if solid is not None:
                color = resolve_color_elem(_extract_color_node(solid), theme_colors, clr_map)
        result[key] = {"font_pt": sz, "color": color}
    return result


def get_xfrm_bbox(elem: ET.Element) -> Optional[Dict[str, int]]:
    """读取形状 <p:spPr>/<a:xfrm> 的 bbox（EMU）。"""
    a, p = NS["a"], NS["p"]
    xfrm = elem.find(f"./{{{p}}}spPr/{{{a}}}xfrm")
    if xfrm is None:
        xfrm = elem.find(f"./{{{p}}}xfrm")
    if xfrm is None:
        return None
    off = xfrm.find(f"{{{a}}}off")
    ext = xfrm.find(f"{{{a}}}ext")
    if off is None or ext is None:
        return None
    try:
        return {
            "x": int(off.attrib["x"]),
            "y": int(off.attrib["y"]),
            "cx": int(ext.attrib["cx"]),
            "cy": int(ext.attrib["cy"]),
        }
    except (KeyError, ValueError):
        return None


def extract_shape_text(sp_elem: ET.Element) -> str:
    """提取形状内全部纯文本（按段落换行）。"""
    a, p = NS["a"], NS["p"]
    tx = sp_elem.find(f"{{{p}}}txBody")
    if tx is None:
        return ""
    paras: List[str] = []
    for para in tx.findall(f"{{{a}}}p"):
        parts: List[str] = []
        for child in para:
            tag = child.tag.split("}")[-1]
            if tag == "r":
                t = child.find(f"{{{a}}}t")
                if t is not None and t.text:
                    parts.append(t.text)
            elif tag == "fld":
                t = child.find(f"{{{a}}}t")
                if t is not None and t.text:
                    parts.append(t.text)
            elif tag == "br":
                parts.append("\n")
        paras.append("".join(parts))
    return "\n".join(paras).strip()


def extract_placeholder_meta(sp_elem: ET.Element) -> Dict[str, Any]:
    """提取 <p:sp> 的占位符元数据、名称、ID 及几何框。"""
    p = NS["p"]
    c_nv_pr = sp_elem.find(f"./{{{p}}}nvSpPr/{{{p}}}cNvPr")
    nv_pr = sp_elem.find(f"./{{{p}}}nvSpPr/{{{p}}}nvPr")
    ph = nv_pr.find(f"{{{p}}}ph") if nv_pr is not None else None
    is_ph = ph is not None
    ph_type = ph.attrib.get("type", "") if is_ph else ""
    ph_idx = ph.attrib.get("idx") if is_ph else None
    if is_ph and not ph_type:
        # OOXML 中省略 type 通常对应 body/obj
        ph_type = "body"
    return {
        "id": c_nv_pr.attrib.get("id", "") if c_nv_pr is not None else "",
        "name": c_nv_pr.attrib.get("name", "") if c_nv_pr is not None else "",
        "is_ph": is_ph,
        "ph_type": ph_type,
        "ph_idx": ph_idx,
        "bbox": get_xfrm_bbox(sp_elem),
        "text": extract_shape_text(sp_elem),
    }


def extract_shape_def_style(sp_elem: ET.Element, theme_colors: Dict[str, str], clr_map: Dict[str, str]) -> Dict[str, Any]:
    """提取占位符默认字号、颜色与字体。"""
    a, p = NS["a"], NS["p"]
    sz = None
    color = None
    latin = ""
    ea = ""
    for xpath in (
        f"./{{{p}}}txBody/{{{a}}}lstStyle/{{{a}}}lvl1pPr/{{{a}}}defRPr",
        f"./{{{p}}}txBody/{{{a}}}p/{{{a}}}r/{{{a}}}rPr",
        f"./{{{p}}}txBody/{{{a}}}p/{{{a}}}pPr/{{{a}}}defRPr",
    ):
        node = sp_elem.find(xpath)
        if node is None:
            continue
        if sz is None and "sz" in node.attrib:
            try:
                sz = float(node.attrib["sz"]) / 100.0
            except ValueError:
                pass
        if color is None:
            solid = node.find(f"{{{a}}}solidFill")
            if solid is not None:
                color = resolve_color_elem(_extract_color_node(solid), theme_colors, clr_map)
        if not latin:
            ln = node.find(f"{{{a}}}latin")
            if ln is not None:
                latin = ln.attrib.get("typeface", "")
        if not ea:
            en = node.find(f"{{{a}}}ea")
            if en is not None:
                ea = en.attrib.get("typeface", "")
    return {"font_pt": sz, "color": color, "latin": latin, "ea": ea}


# -------------------- 中英混排文本估算与字号阶梯 --------------------

def _is_cjk_char(ch: str) -> bool:
    cp = ord(ch)
    return (
        0x2E80 <= cp <= 0x9FFF
        or 0xF900 <= cp <= 0xFAFF
        or 0x3000 <= cp <= 0x303F
        or 0xFF00 <= cp <= 0xFFEF
        or 0xAC00 <= cp <= 0xD7AF
    )


def estimate_text_width_pt(text: str, font_pt: float, bold: bool = False, fallback_risk: bool = False) -> float:
    """估算中英混排单行文本宽度（单位 pt）。"""
    width = 0.0
    for ch in text:
        if _is_cjk_char(ch):
            width += 1.02 * font_pt
        elif ch == " ":
            width += 0.28 * font_pt
        elif ch in "ilIjtfr.,:;!'|()[]{}":
            width += 0.30 * font_pt
        elif ch in "MWmw@#%&":
            width += 0.80 * font_pt
        elif ch.isupper():
            width += 0.64 * font_pt
        else:
            width += 0.53 * font_pt
    if bold:
        width *= 1.05
    if fallback_risk:
        width *= 1.06
    return width


def wrap_lines_count(text: str, box_w_pt: float, font_pt: float, bold: bool = False, fallback_risk: bool = False) -> int:
    """估算文本在指定宽度内的换行数。"""
    if box_w_pt <= 1.0:
        return max(1, len(text.splitlines()) or 1)
    total_lines = 0
    for raw_line in (text or "").splitlines() or [""]:
        if not raw_line:
            total_lines += 1
            continue
        cur_w = 0.0
        lines = 1
        # 按 CJK 单字 / 连续 ASCII 词切分，更接近实际折行
        tokens = re.findall(r"[\u2e80-\u9fff\uf900-\ufaff\u3000-\u303f\uff00-\uffef]|[^\s\u2e80-\u9fff\uf900-\ufaff\u3000-\u303f\uff00-\uffef]+|\s+", raw_line)
        for tok in tokens:
            tw = estimate_text_width_pt(tok, font_pt, bold=bold, fallback_risk=fallback_risk)
            if cur_w == 0.0:
                if tw > box_w_pt:
                    extra = int(tw // box_w_pt)
                    lines += extra
                    cur_w = tw - extra * box_w_pt
                else:
                    cur_w = tw
            elif cur_w + tw <= box_w_pt:
                cur_w += tw
            else:
                if tok.isspace():
                    continue
                lines += 1
                if tw > box_w_pt:
                    extra = int(tw // box_w_pt)
                    lines += extra
                    cur_w = tw - extra * box_w_pt
                else:
                    cur_w = tw
        total_lines += lines
    return max(1, total_lines)


def estimate_text_box_height_pt(
    paragraphs: Sequence[str],
    box_w_pt: float,
    font_pt: float,
    line_spacing: float = 1.25,
    space_after_pt: float = 4.0,
    bold: bool = False,
    fallback_risk: bool = False,
) -> Tuple[float, int]:
    """估算多段落在文本框内所需的总高度（pt）与总行数。"""
    total_lines = 0
    for para in paragraphs:
        total_lines += wrap_lines_count(para, box_w_pt, font_pt, bold=bold, fallback_risk=fallback_risk)
    num_p = max(1, len(paragraphs))
    total_h = total_lines * font_pt * line_spacing + max(0, num_p - 1) * space_after_pt
    return total_h, total_lines


def fit_font_size_to_box(
    paragraphs: Sequence[str],
    box_w_emu: int,
    box_h_emu: int,
    start_pt: float,
    min_pt: float,
    line_spacing: float = 1.25,
    space_after_pt: float = 4.0,
    bold: bool = False,
    fallback_risk: bool = False,
    pad_lr_emu: int = 91440,
    pad_tb_emu: int = 45720,
) -> Dict[str, Any]:
    """在字号阶梯内自动微调字号，绝不压到 min_pt 以下硬塞溢出。"""
    eff_w_pt = max(18.0, (box_w_emu - 2 * pad_lr_emu) / EMU_PER_PT)
    eff_h_pt = max(10.0, (box_h_emu - 2 * pad_tb_emu) / EMU_PER_PT)

    cand = float(start_pt)
    while cand >= min_pt - 1e-6:
        req_h, lines = estimate_text_box_height_pt(
            paragraphs, eff_w_pt, cand, line_spacing=line_spacing,
            space_after_pt=space_after_pt, bold=bold, fallback_risk=fallback_risk,
        )
        if req_h <= eff_h_pt:
            return {
                "font_pt": round(cand, 1),
                "overflows": False,
                "required_h_pt": round(req_h, 1),
                "box_h_pt": round(eff_h_pt, 1),
                "lines": lines,
                "action_recommendation": "none",
            }
        cand -= 1.0 if cand - min_pt >= 1.0 else 0.5
        if cand < min_pt and abs(cand - min_pt) > 0.49:
            break

    req_h, lines = estimate_text_box_height_pt(
        paragraphs, eff_w_pt, min_pt, line_spacing=line_spacing,
        space_after_pt=space_after_pt, bold=bold, fallback_risk=fallback_risk,
    )
    ratio = req_h / eff_h_pt if eff_h_pt > 0 else 2.0
    rec = "split_slide" if ratio > 1.35 else ("two_column_or_condense" if ratio > 1.15 else "condense_text")
    return {
        "font_pt": round(float(min_pt), 1),
        "overflows": True,
        "required_h_pt": round(req_h, 1),
        "box_h_pt": round(eff_h_pt, 1),
        "lines": lines,
        "overflow_ratio": round(ratio, 2),
        "action_recommendation": rec,
    }


# -------------------- 图像尺寸与等比缩放 --------------------

def _parse_png_size(data: bytes) -> Optional[Tuple[int, int]]:
    if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        return struct.unpack(">II", data[16:24])
    return None


def _parse_gif_size(data: bytes) -> Optional[Tuple[int, int]]:
    if len(data) >= 10 and data[:6] in (b"GIF87a", b"GIF89a"):
        return struct.unpack("<HH", data[6:10])
    return None


def _parse_bmp_size(data: bytes) -> Optional[Tuple[int, int]]:
    if len(data) >= 26 and data[:2] == b"BM":
        w, h = struct.unpack("<ii", data[18:26])
        return abs(w), abs(h)
    return None


def _parse_jpeg_size(data: bytes) -> Optional[Tuple[int, int]]:
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        return None
    i = 2
    n = len(data)
    while i < n:
        if data[i] != 0xFF:
            i += 1
            continue
        while i < n and data[i] == 0xFF:
            i += 1
        if i >= n:
            break
        marker = data[i]
        i += 1
        if marker in (0xD8, 0xD9) or (0xD0 <= marker <= 0xD7):
            continue
        if i + 2 > n:
            break
        seg_len = struct.unpack(">H", data[i : i + 2])[0]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            if i + 7 <= n:
                h, w = struct.unpack(">HH", data[i + 3 : i + 7])
                return w, h
            break
        i += seg_len
    return None


def _parse_svg_size(data: bytes) -> Optional[Tuple[float, float]]:
    try:
        text = data.decode("utf-8", errors="ignore")
        root = ET.fromstring(text)
    except ET.ParseError:
        return None
    vb = root.attrib.get("viewBox") or root.attrib.get("viewbox")
    if vb:
        parts = [p for p in re.split(r"[\s,]+", vb.strip()) if p]
        if len(parts) == 4:
            try:
                w, h = float(parts[2]), float(parts[3])
                if w > 0 and h > 0:
                    return w, h
            except ValueError:
                pass
    def _num(s: Optional[str]) -> Optional[float]:
        if not s:
            return None
        m = re.match(r"^\s*([0-9]+(?:\.[0-9]+)?)", s)
        return float(m.group(1)) if m else None
    w, h = _num(root.attrib.get("width")), _num(root.attrib.get("height"))
    if w and h and w > 0 and h > 0:
        return w, h
    return None


def get_image_size(path_or_bytes: Path | str | bytes, ext_hint: str = "") -> Optional[Tuple[float, float]]:
    """读取图像像素/逻辑尺寸（优先 PIL，回退纯标准库头解析）。"""
    if isinstance(path_or_bytes, (bytes, bytearray)):
        data = bytes(path_or_bytes)
        ext = ext_hint.lower().lstrip(".")
    else:
        p = Path(path_or_bytes)
        data = p.read_bytes()
        ext = (ext_hint or p.suffix).lower().lstrip(".")

    if ext == "svg":
        return _parse_svg_size(data)

    for parser in (_parse_png_size, _parse_jpeg_size, _parse_gif_size, _parse_bmp_size):
        res = parser(data)
        if res and res[0] > 0 and res[1] > 0:
            return float(res[0]), float(res[1])

    if importlib.util.find_spec("PIL") is not None:
        try:
            from io import BytesIO
            from PIL import Image  # type: ignore

            with Image.open(BytesIO(data)) as im:
                return float(im.width), float(im.height)
        except Exception:
            return None
    return None


def compute_contain_fit(
    src_w: float, src_h: float, box_x: int, box_y: int, box_w: int, box_h: int
) -> Dict[str, Any]:
    """按 contain 模式等比缩放并居中嵌入目标容器（畸变率 < 1%）。"""
    if src_w <= 0 or src_h <= 0 or box_w <= 0 or box_h <= 0:
        raise ValueError("图像或容器尺寸必须大于 0")
    scale = min(box_w / src_w, box_h / src_h)
    dst_w = max(1, int(round(src_w * scale)))
    dst_h = max(1, int(round(src_h * scale)))
    x = box_x + (box_w - dst_w) // 2
    y = box_y + (box_h - dst_h) // 2
    src_ratio = src_w / src_h
    dst_ratio = dst_w / dst_h
    distortion = abs(dst_ratio / src_ratio - 1.0) * 100.0
    return {
        "x": x,
        "y": y,
        "cx": dst_w,
        "cy": dst_h,
        "scale_emu_per_px": round(scale, 2),
        "src_ratio": round(src_ratio, 4),
        "dst_ratio": round(dst_ratio, 4),
        "distortion_pct": round(distortion, 4),
        "mode": "contain",
    }


def compute_distortion_pct(
    src_w: float,
    src_h: float,
    dst_cx: int,
    dst_cy: int,
    src_rect: Optional[Dict[str, int]] = None,
) -> float:
    """计算目标 EMU 框相对原始图像（含 srcRect 裁切）的宽高比畸变百分比。"""
    if src_w <= 0 or src_h <= 0 or dst_cx <= 0 or dst_cy <= 0:
        return 0.0
    l = t = r = b = 0.0
    if src_rect:
        l = max(0.0, float(src_rect.get("l", 0)) / 100000.0)
        t = max(0.0, float(src_rect.get("t", 0)) / 100000.0)
        r = max(0.0, float(src_rect.get("r", 0)) / 100000.0)
        b = max(0.0, float(src_rect.get("b", 0)) / 100000.0)
    eff_w = src_w * max(0.01, 1.0 - l - r)
    eff_h = src_h * max(0.01, 1.0 - t - b)
    src_ratio = eff_w / eff_h
    dst_ratio = dst_cx / dst_cy
    return round(abs(dst_ratio / src_ratio - 1.0) * 100.0, 3)


# -------------------- 图表编号与交叉引用提取 --------------------

def _canonical_kind(prefix: str) -> str:
    low = prefix.lower().rstrip(".")
    if low in ("fig", "figs", "figure", "figures", "图"):
        return "fig"
    return "table"


def extract_figure_ids(text: str) -> List[str]:
    """从文本提取规范化图表编号（如 fig:1、table:2，支持范围 Figs. 1-3）。"""
    found: List[str] = []
    seen: set[str] = set()
    s = text or ""

    for m in FIG_REF_RANGE_RE.finditer(s):
        kind = _canonical_kind(m.group(1))
        a_num, b_num = int(m.group(2)), int(m.group(3))
        if 0 < a_num <= b_num and (b_num - a_num) <= 20:
            for k in range(a_num, b_num + 1):
                cid = f"{kind}:{k}"
                if cid not in seen:
                    seen.add(cid)
                    found.append(cid)

    for m in FIG_DECL_RE.finditer(s):
        prefix = m.group(1) or m.group(3)
        num_str = m.group(2) or m.group(4)
        kind = _canonical_kind(prefix)
        num = int(num_str)
        cid = f"{kind}:{num}"
        if cid not in seen:
            seen.add(cid)
            found.append(cid)
    return found


def is_boilerplate_text(text: str) -> Optional[str]:
    """检测是否残留占位符提示词；命中返回匹配片段。"""
    s = (text or "").strip()
    if not s:
        return None
    for pat in BOILERPLATE_PATTERNS:
        m = pat.search(s)
        if m:
            return m.group(0)
    return None
